#!/usr/bin/env python3
"""F10 — MCP invocation audit log (FIX-DESIGN 2026-12-11).

Every ``mem0-local`` / ``mem0-companion`` tool call appends one JSON line to a
daily file (``mcp-YYYY-MM-DD.jsonl``) so an MCP call can be lined up with the
agentic chat that produced it. ``initialize`` is logged once per server
process; ``ping`` and ``tools/list`` are not logged.

**Stdlib only** — no ``mem0`` and no ``mem0_adapter`` imports — so the stack's
``mem0_mcp.py`` can use a copy of this file without the adapter on
``sys.path``. A log failure is always swallowed: the audit must never fail an
MCP call and must never write to stdout (stdio protocol).
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import re
import datetime as _datetime_mod
import time
import uuid
from pathlib import Path
from typing import Any


def _dt():
    """Dynamic datetime-class lookup so tests can freeze ``datetime.datetime``."""
    return _datetime_mod.datetime

DEFAULT_LOG_DIR = r"C:\temp\logs\mem0"
DEFAULT_MAX_CHARS = 300
EXCERPT_CHARS = 120
FILE_PREFIX = "mcp-"
FILE_SUFFIX = ".jsonl"
ENV_LOG_DIR = ("MEM0_CODE_MCP_LOG_DIR", "PLUGIN_OPTION_MCP_LOG_DIR")
ENV_DATA_DIR = ("MEM0_CODE_DATA_DIR", "MEM0_PLUGIN_DATA_DIR",
                "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA")
DEFAULT_PLUGIN_DATA_DIR_NAME = "vscode-copilot-plugin"
DEFAULT_STACK_INSTALL = r"C:\git\ad-hoc\mem0-install"

# Same secret shapes as the vendored memory_core.redact (kept here so the
# stack-side copy scrubs identically when memory_core is not importable).
_SECRET_PATTERNS = [
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)[^\s\"']+"),
    re.compile(
        r"(?i)((?:api[_-]?key|secret[_-]?access[_-]?key|session[_-]?token)"
        r"\s*[:=]\s*)[^\s\"']+"
    ),
    re.compile(
        r"(?i)((?:access[_-]?token|refresh[_-]?token|password|credential)"
        r"\s*[:=]\s*)[^\s&\"']+"
    ),
    re.compile(r"\b(?:sk|m0|mem0_sk|psk)-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\b(?:ASIA|AKIA)[A-Z0-9]{12,}\b"),
    re.compile(r"\b(?:ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9_\-]{12,}\b"),
    re.compile(
        r'(?i)("(?:api[_-]?key|password|secret(?:[_-]?access[_-]?key)?'
        r'|(?:access|refresh|session)[_-]?token|token|authorization|credential'
        r')"\s*:\s*")(?:\\.|[^"\\])*'
    ),
]

# Per-tool argument allowlists (F10.2): never log the raw payload.
_ARG_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "conversation_search": ("query", "project", "date_from", "date_to", "limit"),
    "conversation_open": ("session_id", "machine"),
    "conversation_list": ("project", "origin", "date_from", "date_to", "limit"),
    "memory_sources": ("memory_id",),
    "search_memory": ("query", "top_k", "user_id"),
    "list_memories": ("user_id",),
    "update_memory": ("memory_id",),
    "delete_memory": ("memory_id",),
}

_state: dict[str, Any] | None = None


# --------------------------------------------------------------------- helpers


def _redact(text: str) -> str:
    try:
        from memory_core import redact  # vendored core, when importable

        return redact(text)
    except Exception:  # noqa: BLE001 - stack copy has no memory_core
        for pattern in _SECRET_PATTERNS:
            if pattern.groups:
                text = pattern.sub(r"\1[REDACTED]", text)
            else:
                text = pattern.sub("[REDACTED]", text)
        return text


def _bound(value: Any, limit: int) -> Any:
    """Redact first, then bound: a secret straddling the bound is scrubbed."""
    if not isinstance(value, str):
        return value
    text = _redact(value)
    if len(text) <= limit:
        return text
    marker = f"...[+{len(text) - limit + 4}]"
    return text[: max(0, limit - len(marker))] + marker


def _env(env: Any) -> Any:
    return os.environ if env is None else env


def _env_get(env: Any, name: str) -> str:
    try:
        v = env.get(name)
    except AttributeError:
        return ""
    if v is not None:
        return str(v)
    for k, val in env.items():
        if str(k).upper() == name:
            return str(val)
    return ""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _plugin_data_dir(env: Any) -> Path:
    for name in ENV_DATA_DIR:
        v = _env_get(env, name)
        if v:
            try:
                return Path(v).expanduser()
            except (OSError, ValueError):
                continue
    try:
        return Path.home() / ".mem0" / DEFAULT_PLUGIN_DATA_DIR_NAME
    except (OSError, RuntimeError):
        return Path(DEFAULT_PLUGIN_DATA_DIR_NAME)


def resolve_log_dir(env: Any = None) -> Path:
    """Shared resolver (F10.4): env > plugin config > stack config > default.

    A relative ``mcp_log_dir`` resolves against the directory of the config
    file that supplied it. Unreadable configs are ignored, never fatal.
    """
    env = _env(env)
    for name in ENV_LOG_DIR:
        v = _env_get(env, name)
        if v.strip():
            try:
                return Path(v).expanduser()
            except (OSError, ValueError):
                continue
    plugin_cfg_path = _plugin_data_dir(env) / "config.json"
    plugin_cfg = _read_json(plugin_cfg_path)
    value = plugin_cfg.get("mcp_log_dir")
    if isinstance(value, str) and value.strip():
        p = Path(value).expanduser()
        return p if p.is_absolute() else plugin_cfg_path.parent / p
    install = plugin_cfg.get("mem0_install")
    install_dir = Path(str(install)) if isinstance(install, str) and str(install).strip() \
        else Path(DEFAULT_STACK_INSTALL)
    stack_cfg = _read_json(install_dir / "config.json")
    value = stack_cfg.get("mcp_log_dir")
    if isinstance(value, str) and value.strip():
        p = Path(value).expanduser()
        return p if p.is_absolute() else install_dir / p
    return Path(DEFAULT_LOG_DIR)


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.strip().lower() in ("1", "true", "yes", "on"):
            return True
        if value.strip().lower() in ("0", "false", "no", "off"):
            return False
    return default


def _coerce_int(value: Any, default: int | None) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _apply_retention(directory: Path, days: int) -> None:
    """Delete only ``mcp-*.jsonl`` files we own whose dated name is too old."""
    try:
        candidates = list(directory.glob(f"{FILE_PREFIX}*{FILE_SUFFIX}"))
    except OSError:
        return
    today = _dt().now().date()
    for path in candidates:
        stem = path.name[len(FILE_PREFIX):-len(FILE_SUFFIX)]
        date_text = stem[-10:]
        if stem == "server" or len(date_text) != 10:
            continue
        try:
            file_date = _dt().strptime(date_text, "%Y-%m-%d").date()
        except ValueError:
            continue  # foreign name (mcp-old.jsonl): never touch
        if (today - file_date).days > days:
            try:
                path.unlink()
            except OSError:
                pass


def configure(cfg: Any = None, *, env: Any = None) -> None:
    """Resolve dir/switches and cache them. Never raises (F10.5)."""
    global _state
    try:
        env = _env(env)
        plugin_cfg = _read_json(_plugin_data_dir(env) / "config.json")
        if cfg is not None:
            get = getattr(cfg, "get", None)
            if callable(get):
                plugin_cfg = {**plugin_cfg, **{
                    k: get(k) for k in ("mcp_log_dir", "mcp_log_enabled",
                                        "mcp_log_max_chars", "mcp_log_include_args",
                                        "mcp_log_retention_days")
                    if get(k) is not None}}
        enabled = _coerce_bool(_env_get(env, "MEM0_CODE_MCP_LOG_ENABLED")
                               or _env_get(env, "PLUGIN_OPTION_MCP_LOG_ENABLED")
                               or plugin_cfg.get("mcp_log_enabled", True), True)
        max_chars = _coerce_int(_env_get(env, "MEM0_CODE_MCP_LOG_MAX_CHARS")
                                or plugin_cfg.get("mcp_log_max_chars"),
                                DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS
        include_args = _coerce_bool(_env_get(env, "MEM0_CODE_MCP_LOG_INCLUDE_ARGS")
                                    or plugin_cfg.get("mcp_log_include_args", True), True)
        retention_raw = _env_get(env, "MEM0_CODE_MCP_LOG_RETENTION_DAYS") or \
            plugin_cfg.get("mcp_log_retention_days")
        retention = _coerce_int(retention_raw, None) if retention_raw is not None else None
        log_dir = resolve_log_dir(env)
        data_dir = Path(cfg.data_dir) if cfg is not None and getattr(cfg, "data_dir", None) \
            else _plugin_data_dir(env)
        _state = {
            "enabled": enabled,
            "log_dir": log_dir,
            "fallback_dir": data_dir / "logs" / "mcp",
            "max_chars": max(16, int(max_chars)),
            "include_args": include_args,
            "retention_days": retention,
            "conn": uuid.uuid4().hex[:8],
        }
        if retention is not None and retention >= 0:
            for directory in (_state["log_dir"], _state["fallback_dir"]):
                try:
                    _apply_retention(directory, retention)
                except OSError:
                    pass
    except Exception:  # noqa: BLE001 - configuration must never break a server
        _state = {"enabled": False, "log_dir": None, "fallback_dir": None,
                  "max_chars": DEFAULT_MAX_CHARS, "include_args": False,
                  "retention_days": None, "conn": uuid.uuid4().hex[:8]}


def conn_id() -> str:
    if _state is None:
        configure()
    assert _state is not None
    return _state["conn"]


# --------------------------------------------------------------------- summaries


def summarize_args(tool: str, arguments: Any) -> dict[str, Any]:
    """Per-tool bounded/redacted arg summary; never the raw payload (F10.2)."""
    out: dict[str, Any] = {}
    if _state is None:
        configure()
    assert _state is not None
    limit = _state["max_chars"]
    if not isinstance(arguments, dict):
        return out
    if tool == "add_memory":
        content = arguments.get("content")
        if isinstance(content, str):
            out["content_chars"] = len(content)
            out["content_excerpt"] = _bound(content[:EXCERPT_CHARS], EXCERPT_CHARS)
        return out
    if tool == "update_memory":
        text = arguments.get("text")
        if isinstance(text, str):
            out["text_chars"] = len(text)
    for key in _ARG_ALLOWLIST.get(tool, ()):
        value = arguments.get(key)
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = _bound(value, limit)
    return out


def summarize_result(tool: str, result: Any) -> dict[str, Any]:
    """Counts/ids only, never full text (F10.2). Defensive on any shape."""
    out: dict[str, Any] = {}
    try:
        if isinstance(result, dict):
            if tool == "conversation_search" and "count" in result:
                out["count"] = result.get("count")
            elif tool == "conversation_list" and isinstance(result.get("sessions"), list):
                out["count"] = len(result["sessions"])
            elif tool in ("conversation_open", "memory_sources") and "session_id" in result:
                out["session_id"] = _bound(str(result["session_id"]), 120)
            elif tool == "add_memory" and isinstance(result.get("results"), list):
                out["added"] = len(result["results"])
            elif tool in ("search_memory", "list_memories"):
                for key in ("results", "memories"):
                    if isinstance(result.get(key), list):
                        out["count"] = len(result[key])
                        break
            elif tool == "update_memory" and "memory_id" in result:
                out["updated"] = _bound(str(result["memory_id"]), 120)
            elif tool == "delete_memory" and "deleted" in result:
                out["deleted"] = _bound(str(result["deleted"]), 120)
        elif isinstance(result, list):
            out["count"] = len(result)
    except Exception:  # noqa: BLE001 - summaries must never break a call
        return {}
    return out


# --------------------------------------------------------------------- writing


def _write_line(directory: Path, line: bytes) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{FILE_PREFIX}{_dt().now().date().isoformat()}{FILE_SUFFIX}"
        fd = os.open(str(path), os.O_APPEND | os.O_CREAT | os.O_WRONLY)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def record(*, server: str, tool: str, arguments: Any = None, result: Any = None,
           status: str = "ok", error: Any = None, duration_ms: float | None = None,
           rpc_id: Any = None, conn: str | None = None, kind: str = "tool",
           client: Any = None) -> None:
    """Append one audit line. Swallows every failure; never touches stdout."""
    try:
        # No auto-configure here: a server that never calls configure() (e.g.
        # an imported handle_request in tests) must not write anywhere.
        if _state is None or not _state["enabled"] or _state["log_dir"] is None:
            return
        now = _dt().now().astimezone()
        line: dict[str, Any] = {
            "ts": now.isoformat(timespec="milliseconds"),
            "epoch_ms": int(now.timestamp() * 1000),
            "kind": kind,
            "server": server,
            "tool": tool,
            "conn": conn or _state["conn"],
            "pid": os.getpid(),
            "cwd": os.getcwd(),
            "status": status,
        }
        if rpc_id is not None:
            line["rpc_id"] = rpc_id
        if duration_ms is not None:
            line["duration_ms"] = round(float(duration_ms), 1)
        if client is not None:
            line["client"] = client if isinstance(client, dict) else {"info": str(client)}
        if kind == "tool":
            if _state["include_args"] and arguments is not None:
                line["args"] = summarize_args(tool, arguments)
            if result is not None:
                summary = summarize_result(tool, result)
                if summary:
                    line["result"] = summary
        if status == "error" and error is not None:
            line["error"] = {
                "type": type(error).__name__ if not isinstance(error, str) else "Error",
                "message": _bound(str(error), _state["max_chars"]),
            }
        payload = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")
        if not _write_line(_state["log_dir"], payload):
            line["log_fallback"] = True
            payload = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")
            if _state["fallback_dir"] is None or \
                    not _write_line(_state["fallback_dir"], payload):
                return  # both dirs failed: drop the line silently
    except Exception:  # noqa: BLE001 - the audit must never fail the MCP call
        return


# --------------------------------------------------------------------- decorator


def audit_tool(server: str, tool_name: str | None = None):
    """Decorator for FastMCP tools (mem0-local side). Sync and async safe."""
    def deco(fn):
        name = tool_name or getattr(fn, "__name__", "tool")

        def _bound_args(a: tuple, kw: dict) -> dict:
            """Call arguments mapped onto declared parameter names."""
            try:
                bound = inspect.signature(fn).bind(*a, **kw)
                return dict(bound.arguments)
            except (TypeError, ValueError):
                return dict(kw)

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrapper(*a, **kw):
                started = time.perf_counter()
                try:
                    out = await fn(*a, **kw)
                except BaseException as exc:
                    _audit(server, name, _bound_args(a, kw), None, exc, started)
                    raise
                _audit(server, name, _bound_args(a, kw), out, None, started)
                return out
            try:
                awrapper.__signature__ = inspect.signature(fn)
            except (TypeError, ValueError):
                pass
            return awrapper

        @functools.wraps(fn)
        def wrapper(*a, **kw):
            started = time.perf_counter()
            try:
                out = fn(*a, **kw)
            except BaseException as exc:
                _audit(server, name, _bound_args(a, kw), None, exc, started)
                raise
            _audit(server, name, _bound_args(a, kw), out, None, started)
            return out
        try:
            wrapper.__signature__ = inspect.signature(fn)
        except (TypeError, ValueError):
            pass
        return wrapper
    return deco


def _audit(server: str, tool: str, arguments: Any, out: Any,
           exc: BaseException | None, started: float) -> None:
    try:
        if _state is None:
            # Stack servers decorate without an explicit configure() call.
            configure()
        record(server=server, tool=tool, arguments=arguments, result=out,
               status="error" if exc else "ok", error=exc,
               duration_ms=(time.perf_counter() - started) * 1000)
    except Exception:  # noqa: BLE001
        return


# --------------------------------------------------------------------- status aid


def status_summary(env: Any = None) -> dict[str, Any]:
    """Resolved dir + writability + today's size, for ``status`` (F10.4)."""
    out: dict[str, Any] = {}
    try:
        directory = resolve_log_dir(env)
        out["dir"] = str(directory)
        # Never create the dir here (status is read-only); a missing dir is
        # created by the first record() instead.
        writable = None
        if directory.is_dir():
            try:
                probe = directory / ".mem0-write-probe"
                probe.write_text("", encoding="utf-8")
                probe.unlink()
                writable = True
            except OSError:
                writable = False
        out["writable"] = writable
        today = directory / f"{FILE_PREFIX}{_dt().now().date().isoformat()}{FILE_SUFFIX}"
        try:
            out["today_bytes"] = today.stat().st_size if today.is_file() else 0
        except OSError:
            out["today_bytes"] = None
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:200]
    return out
