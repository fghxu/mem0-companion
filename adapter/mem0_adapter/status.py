"""``python -m mem0_adapter status`` — operator diagnostics (SPEC R-OBS-02/03).

``status --paths`` prints the data dir, the live hooks file, the resolved hook
interpreter and every log/db with existence, size and last-write time. Without
``--paths`` it adds the hook counts in the live hooks file, pending handoffs, registry
totals, duplicate rate and the last successful flush.

Secret hygiene (TC-SEC-04): this module never reads a secret *value* into its output.
Config is rendered through ``_redact_mapping`` which masks anything that looks like a
credential, and the LLM key is reported only as "set"/"unset" by source. Nothing here
imports mem0, fastembed or a network client, so ``status`` works on a machine where the
stack is down — which is exactly when it gets run.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import platforms
from mem0_adapter.config import load_config_safe

# Keys whose *value* must never appear in output, whatever the config file says.
_SECRET_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|credential|authorization|access[_-]?key)"
)
_MASK = "***"

# The files an operator asks about, in the order they are most useful for triage.
FILE_SPECS = (
    ("config", ("config.json",)),
    ("install_state", ("install-state.json",)),
    ("registry", ("provenance.db",)),
    ("evidence", ("evidence.sqlite3",)),
    ("archive_index", ("archive-index.db",)),
    ("hooks_log", ("logs", "hooks.jsonl")),
    ("plugin_errors", ("logs", "plugin-errors.log")),
    ("bridge_log", ("logs", "bridge.log")),
    ("worker_log", ("flush-worker.log",)),
)


def _mask_value(key: str, value: Any) -> Any:
    if _SECRET_KEY_RE.search(key):
        return _MASK if value not in (None, "", [], {}) else value
    return value


def _redact_mapping(obj: Any) -> Any:
    """Recursively mask credential-looking values in anything we echo."""
    if isinstance(obj, dict):
        return {k: (_MASK if _SECRET_KEY_RE.search(str(k)) else _redact_mapping(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_mapping(v) for v in obj]
    if isinstance(obj, str):
        return _redact_text(obj)
    return obj


# Vendored patterns are the source of truth when core is importable; these mirror them
# so status stays safe even if the vendored tree is missing (fresh checkout, --paths).
_INLINE_SECRET_RE = (
    re.compile(r"\b(?:sk|m0|mem0_sk|psk)-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\b(?:ASIA|AKIA)[A-Z0-9]{12,}\b"),
    re.compile(r"\b(?:ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9_\-]{12,}\b"),
)


def _redact_text(text: str) -> str:
    for pattern in _INLINE_SECRET_RE:
        text = pattern.sub(_MASK, text)
    return text


def _file_entry(name: str, path: Path) -> dict[str, Any]:
    entry: dict[str, Any] = {"name": name, "path": str(path), "exists": False}
    try:
        st = path.stat()
    except OSError:
        return entry
    entry["exists"] = True
    entry["size_bytes"] = st.st_size
    entry["mtime"] = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(
        timespec="seconds"
    )
    return entry


def _hook_summary(path: Path) -> dict[str, Any]:
    """Hook counts + spelling check for the live hooks file (R-OBS-03)."""
    from mem0_adapter import install as install_mod

    out: dict[str, Any] = {"keys": [], "count": 0, "legacy_spellings_present": []}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    hooks = obj.get("hooks") if isinstance(obj, dict) else None
    if not isinstance(hooks, dict):
        return out
    out["keys"] = sorted(hooks)
    out["count"] = len(hooks)
    out["managed"] = bool(obj.get(install_mod.MARKER_KEY))
    out["legacy_spellings_present"] = sorted(
        k for k in hooks if k in set(install_mod.LEGACY_SPELLINGS.values())
    )
    return out


def _registry_summary(path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not path.is_file():
        return out
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            for table, key in (("sessions", "sessions"), ("memories", "memories"),
                               ("dup_marks", "dup_marks"), ("tombstones", "tombstones")):
                try:
                    out[key] = int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                except sqlite3.Error:
                    out[key] = None
            # sync_log is (ts, kind, detail) — kinds in use are sync_state, tombstone and
            # dup_rate. There is no per-flush "ok" row, so the last successful flush is
            # taken from the sessions table, which capture stamps on every pass.
            try:
                rows = con.execute(
                    "SELECT kind, COUNT(*), MAX(ts) FROM sync_log GROUP BY kind"
                ).fetchall()
                out["sync_log"] = {kind: {"count": n, "last": last} for kind, n, last in rows}
            except sqlite3.Error:
                out["sync_log"] = {}
            try:
                by_status = con.execute(
                    "SELECT status, COUNT(*) FROM sessions GROUP BY status"
                ).fetchall()
                out["sessions_by_status"] = {status: n for status, n in by_status}
                out["last_successful_flush"] = con.execute(
                    "SELECT MAX(updated_at) FROM sessions WHERE status='ok'"
                ).fetchone()[0]
            except sqlite3.Error:
                pass
            out["duplicate_rate"] = _last_dup_rate(con)
        finally:
            con.close()
    except sqlite3.Error:
        return out
    return out


def _last_dup_rate(con) -> float | None:
    """Most recent rate recorded by the dedupe post-pass (provenance.last_dup_rate)."""
    try:
        row = con.execute(
            "SELECT detail FROM sync_log WHERE kind='dup_rate' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row or "rate=" not in (row[0] or ""):
        return None
    try:
        return float(row[0].split("rate=", 1)[1].split()[0])
    except (ValueError, IndexError):
        return None


def _pending_handoffs(data_dir: Path) -> dict[str, int]:
    pending = data_dir / "pending"
    try:
        return {
            "queued": sum(1 for _ in pending.glob("*.json")),
            "running": sum(1 for _ in pending.glob("*.running")),
        }
    except OSError:
        return {"queued": 0, "running": 0}


# F2: directories the pre-fix install split its state into (core default and the
# old --harness copilot derivation). They are reported, never merged.
LEGACY_DATA_DIR_NAMES = ("mem0-plugin", "copilot-plugin")


def _legacy_data_dirs(current: Path) -> list[dict[str, Any]]:
    """Legacy split data dirs under ~/.mem0 that still exist (FIX-DESIGN F2)."""
    out: list[dict[str, Any]] = []
    try:
        base = Path.home() / ".mem0"
    except (OSError, RuntimeError):
        return out
    for name in LEGACY_DATA_DIR_NAMES:
        candidate = base / name
        try:
            if candidate.resolve() == current.resolve():
                continue
            if not candidate.is_dir():
                continue
        except OSError:
            continue
        entry: dict[str, Any] = {"path": str(candidate), "pending": 0}
        try:
            entry["pending"] = sum(1 for _ in (candidate / "pending").glob("*.json"))
        except OSError:
            pass
        out.append(entry)
    return out


def quarantine_legacy(*, dry_run: bool = False) -> dict[str, Any]:
    """One-shot cleanup of legacy split-dir handoff jobs (FIX-DESIGN F2, S212).

    Moves ``pending/*.json`` and ``pending/*.running`` from each legacy data dir
    into ``<data>/pending-quarantine/`` so the worker can never pick them up.
    Nothing else is touched — SQLite files and evidence stay in place and are
    never merged, because old evidence is not authoritative.
    """
    current = Path(load_config_safe().data_dir)
    moved: list[str] = []
    failed: list[str] = []
    target = current / "pending-quarantine"
    for entry in _legacy_data_dirs(current):
        legacy = Path(entry["path"])
        for pattern in ("*.json", "*.running"):
            try:
                jobs = sorted((legacy / "pending").glob(pattern))
            except OSError:
                continue
            for job in jobs:
                dest = target / f"{legacy.name}-{job.name}"
                if dry_run:
                    moved.append(str(dest))
                    continue
                try:
                    target.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(job), str(dest))
                    moved.append(str(dest))
                except OSError as exc:
                    platforms.log_stderr(f"quarantine-legacy: {job}: {exc}")
                    failed.append(str(job))
    return {
        "data_dir": str(current),
        "target": str(target),
        "moved": moved,
        "failed": failed,
        "dry_run": dry_run,
    }


def _llm_key_source(cfg) -> str:
    """Where the extraction key would come from — reported as a *source*, never a value."""
    llm = getattr(cfg, "llm", {}) or {}
    if llm.get("api_key"):
        return "config"
    import os

    from mem0_adapter.config import API_KEY_ENV_RE

    env_name = str(llm.get("api_key_env") or "").strip()
    if env_name and not API_KEY_ENV_RE.match(env_name):
        # F6/S610: the config holds a value where a variable name belongs.
        return "invalid-name"
    if env_name and os.environ.get(env_name, ""):
        return "env"
    return "unset"


def status_report(*, paths_only: bool = False) -> dict[str, Any]:
    """Build the report. Never raises: a broken file degrades to ``exists: false``."""
    cfg = load_config_safe()
    data_dir = Path(cfg.data_dir)
    report: dict[str, Any] = {
        "data_dir": str(data_dir),
        "config_path": str(cfg.config_path),
        "user_id": cfg.user_id,
        "machine_id": cfg.machine_id,
        "hook_coverage": cfg.hook_coverage,
        "hook_python_mode": cfg.hook_python,
        "python_exe": cfg.python_exe,
        "hook_python_resolved": platforms.hook_python(
            cfg.python_exe, mode=cfg.hook_python, warnings=[]
        ),
        "config_warnings": list(getattr(cfg, "warnings", []) or []),
        "files": [],
    }
    hooks_file = Path(platforms.hooks_file())
    for name, parts in FILE_SPECS:
        report["files"].append(_file_entry(name, data_dir.joinpath(*parts)))
    report["files"].append(_file_entry("hooks_file", hooks_file))

    if paths_only:
        return report

    report["hooks"] = _hook_summary(hooks_file)
    report["pending_handoffs"] = _pending_handoffs(data_dir)
    report["legacy_data_dirs"] = _legacy_data_dirs(data_dir)
    report["registry"] = _registry_summary(Path(cfg.registry_path))
    report["llm"] = {
        "provider": (getattr(cfg, "llm", {}) or {}).get("provider"),
        "base_url": (getattr(cfg, "llm", {}) or {}).get("base_url"),
        "api_key": _llm_key_source(cfg),
        "allow_cloud_egress": bool((getattr(cfg, "llm", {}) or {}).get("allow_cloud_egress")),
    }
    # The raw config is echoed for diffing, fully masked (TC-SEC-04).
    report["config"] = _redact_mapping(cfg.to_dict() if hasattr(cfg, "to_dict") else {})
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mem0_adapter.status", exit_on_error=False)
    ap.add_argument("--paths", action="store_true", help="paths, sizes and mtimes only")
    ap.add_argument("--json", action="store_true", help="JSON output (default)")
    try:
        args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    except (argparse.ArgumentError, SystemExit) as exc:
        platforms.log_stderr(f"status: {exc}")
        return 0
    try:
        report = status_report(paths_only=bool(getattr(args, "paths", False)))
    except Exception as exc:  # status must never be the thing that fails on you
        platforms.log_stderr(f"status: unexpected failure: {type(exc).__name__}: {exc}")
        return 0
    platforms.log_stdout(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
