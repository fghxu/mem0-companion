#!/usr/bin/env python3
"""Warm recall bridge (DESIGN §12.2) — stdlib HTTP daemon on 127.0.0.1.

Holds one warm :class:`mem0_adapter.recall.Searcher` (fastembed loaded once) so repeated
recalls skip the one-time model load. The cold path (step 7) stays the default and the
fallback; the bridge is an accelerator enabled by ``warm_bridge=true``.

Endpoints:
  GET  /health  -> {"ok":true,"uptime_s":..,"model":".."}
  POST /search  -> body {"query","filters"?,"limit"?,"threshold"?} -> [memory dicts]
                   (same shape as ``Searcher.search``)

Lifecycle: single-instance lock ``<data>\\bridge.lock`` (pid + mtime, stale after 60 s);
idle shutdown after ``bridge_idle_minutes``; logs to ``<data>\\logs\\bridge.log``. Binds
127.0.0.1 exactly (never a routable interface). Never imports mem0.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib import request as urlrequest

# Bootstrap (same pattern as dispatcher.py:27-31): this file is launched by direct
# path (scheduled task, `python -m mem0_adapter` CLI, install probes) with no
# PYTHONPATH, so make `mem0_adapter` importable from its own location first.
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent,):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

LOCK_STALE_SECONDS = 60
DEFAULT_IDLE_MINUTES = 30


# ----------------------------------------------------------------- logging


def _log_to(cfg, msg: str) -> None:
    try:
        logdir = Path(cfg.data_dir) / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        with open(logdir / "bridge.log", "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    except OSError:
        pass


# ----------------------------------------------------------------- lock (single instance)


def lock_path(cfg) -> Path:
    return Path(cfg.data_dir) / "bridge.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # OpenProcess without wait; a dead/invalid pid fails to open.
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            h = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == STILL_ACTIVE
        except Exception:
            return True  # unknown -> assume alive (conservative; stale-mtime still reclaims)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def acquire_lock(cfg, *, now: float | None = None) -> bool:
    """Take the single-instance lock. True = we own it (caller should serve).

    Honors an existing live lock; reclaims a stale one (dead pid, or older than
    LOCK_STALE_SECONDS).
    """
    now = time.time() if now is None else now
    path = lock_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                st = path.stat()
                pid = int(path.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                pid, st = 0, None
            age = (now - st.st_mtime) if st else 0
            if pid and _pid_alive(pid) and age < LOCK_STALE_SECONDS:
                return False  # a live instance owns it
            # stale (dead pid or too old) -> reclaim
            try:
                path.unlink()
            except OSError:
                pass
            continue
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            return True
    return False


def release_lock(cfg) -> None:
    try:
        p = lock_path(cfg)
        if p.is_file() and p.read_text(encoding="utf-8").strip() == str(os.getpid()):
            p.unlink()
    except (OSError, ValueError):
        pass


def touch_lock(cfg) -> None:
    """Refresh the lock mtime (heartbeat) so a live bridge is never seen as stale."""
    try:
        os.utime(lock_path(cfg), None)
    except OSError:
        pass


# ----------------------------------------------------------------- payload builders (pure)


def health_payload(searcher, started_monotonic: float, *, now: float | None = None) -> dict:
    now = time.monotonic() if now is None else now
    return {"ok": True, "uptime_s": round(now - started_monotonic, 1),
            "model": searcher.topology.get("embed_model")}


def search_payload(searcher, body: dict) -> list[dict]:
    query = (body.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    filters = body.get("filters") or {}
    limit = int(body.get("limit") or 10)
    threshold = float(body.get("threshold") or 0.1)
    exclude_archived = bool(body.get("exclude_archived", True))
    if not exclude_archived:
        return searcher.search(
            query, filters=filters, limit=limit, threshold=threshold,
            exclude_archived=False,
        )
    results = searcher.search(query, filters=filters, limit=limit, threshold=threshold)
    return [
        {**item, "semantic_score": item.get("semantic_score", item.get("score"))}
        for item in results
    ]


# ----------------------------------------------------------------- HTTP handler


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "mem0-bridge/0.1"

    def log_message(self, *args) -> None:  # silence default stderr spam
        pass

    def _send(self, code: int, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        srv = self.server
        srv.touch_activity()
        if self.path.rstrip("/") == "/health":
            self._send(200, health_payload(srv.searcher, srv.started_monotonic))
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        srv = self.server
        srv.touch_activity()
        if self.path.rstrip("/") != "/search":
            self._send(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            with srv.search_lock:
                results = search_payload(srv.searcher, body)
            self._send(200, {"results": results})
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # never crash the server on a bad search
            self._send(500, {"ok": False, "error": f"search failed: {exc}"})


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, searcher, *, idle_minutes: float):
        self.searcher = searcher
        self.search_lock = threading.Lock()
        self.started_monotonic = time.monotonic()
        self.last_activity = self.started_monotonic
        self.idle_seconds = max(1.0, idle_minutes * 60)
        super().__init__(addr, BridgeHandler)

    def touch_activity(self) -> None:
        self.last_activity = time.monotonic()

    def idle_expired(self, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return (now - self.last_activity) >= self.idle_seconds


# ----------------------------------------------------------------- client helpers


def _url(cfg, path: str) -> str:
    return f"http://127.0.0.1:{cfg.bridge_port}{path}"


def bridge_health(cfg, *, timeout: float = 0.5) -> dict | None:
    """GET /health. Returns the payload dict, or None if the bridge is unreachable."""
    try:
        with urlrequest.urlopen(_url(cfg, "/health"), timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except (OSError, ValueError):
        return None


def bridge_search(
    cfg, query: str, *, filters: dict, limit: int, threshold: float = 0.1,
    timeout: float = 5.0, exclude_archived: bool = True,
) -> list[dict] | None:
    """POST /search. Returns the memory list, or None on any transport/HTTP failure
    (caller then falls back to the cold path)."""
    payload = json.dumps({
        "query": query, "filters": filters, "limit": limit, "threshold": threshold,
        "exclude_archived": exclude_archived,
    }).encode()
    req = urlrequest.Request(_url(cfg, "/search"), data=payload,
                             headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())["results"]
    except (OSError, ValueError, KeyError):
        return None


def spawn_bridge(cfg) -> bool:
    """Spawn the bridge detached. Returns True if a child was started (not that it is up)."""
    import subprocess

    here = Path(__file__).resolve()
    adapter_dir = here.parent.parent  # .../adapter
    cmd = [cfg.python_exe, str(here)]
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = (subprocess.DETACHED_PROCESS
                                  | subprocess.CREATE_NEW_PROCESS_GROUP)
        flags["startupinfo"] = subprocess.STARTUPINFO(
            dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
    else:
        flags["start_new_session"] = True
    try:
        subprocess.Popen(cmd, cwd=str(adapter_dir), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
        return True
    except OSError:
        return False


def bridge_alive_fast(cfg, *, now: float | None = None) -> bool:
    """Check the local lock and pid without making a network request."""
    now = time.time() if now is None else now
    path = lock_path(cfg)
    try:
        stat = path.stat()
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        return False
    return pid > 0 and now - stat.st_mtime < 3 and _pid_alive(pid)


def spawn_bridge_async(cfg) -> bool:
    """Start at most one detached spawn attempt every 30 seconds per data dir."""
    stamp = Path(cfg.data_dir) / "bridge.spawn"
    now = time.time()
    try:
        previous = float(stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        previous = 0.0
    if now - previous < 30:
        return False
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(repr(now), encoding="utf-8")
    except OSError:
        return False
    return spawn_bridge(cfg)


def ensure_bridge(cfg) -> bool:
    """Make sure a bridge is serving. True if reachable (already up or spawned+up)."""
    if bridge_health(cfg) is not None:
        return True
    if not spawn_bridge(cfg):
        return False
    for _ in range(20):  # wait up to ~4s for it to come up
        time.sleep(0.2)
        if bridge_health(cfg) is not None:
            return True
    return False


# ----------------------------------------------------------------- serve


def serve(cfg, *, searcher=None) -> int:
    """Run the bridge in this process (blocking). Returns a process exit code."""
    from mem0_adapter import recall

    if not acquire_lock(cfg):
        _log_to(cfg, "another bridge instance is live; exiting")
        return 0  # single-instance: exit quietly, existing one keeps serving (TC-BRG-02)

    searcher = searcher or recall.Searcher(topology=recall.load_topology(cfg))
    try:
        searcher.warm()
    except Exception as exc:
        _log_to(cfg, f"model warm failed: {exc}")

    idle_minutes = float(cfg.bridge_idle_minutes or DEFAULT_IDLE_MINUTES)
    try:
        httpd = BridgeServer(("127.0.0.1", int(cfg.bridge_port)), searcher,
                             idle_minutes=idle_minutes)
    except BaseException:
        release_lock(cfg)
        raise
    _log_to(cfg, f"serving on 127.0.0.1:{cfg.bridge_port} idle={idle_minutes}m pid={os.getpid()}")

    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(1.0):
            touch_lock(cfg)
            if httpd.idle_expired():
                _log_to(cfg, "idle timeout; shutting down")
                httpd.shutdown()
                return

    t = threading.Thread(target=monitor, daemon=True)
    t.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
        release_lock(cfg)
    return 0


def main(argv: list[str] | None = None) -> int:
    from mem0_adapter.config import load_config

    del argv
    cfg = load_config()
    return serve(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
