"""Install/uninstall logic (DESIGN §17) — the testable core behind install.ps1.

PowerShell drives the flow (params, task registration, elevation), but every decision
that must be correct — hooks rendering, idempotent MCP registration, surgical uninstall,
pre-flight checks — lives here as pure, unit-testable functions. install.ps1 calls
``python -m mem0_adapter.install <subcommand>`` so the same code is exercised by the
conformance harness (TC-INS-*).

The rendered hooks file carries a ``_mem0-adapter`` marker key; uninstall removes the
file ONLY when that marker matches (TC-INS-04/05), so a user's own hooks files are never
touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from mem0_adapter import platforms

MARKER_KEY = "_mem0-adapter"
MARKER = {"managed_by": "mem0-vscode-copilot-adapter", "version": 1}

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "hooks" / "hooks.json.template"

# coverage -> (canonical_camel_key, dispatcher_action, timeout_seconds)  (DESIGN §6.1).
# Exactly ONE key per event: registering both the camelCase and the PascalCase spelling
# makes the harness fire every hook twice (R-HST-01).
COVERAGE_EVENTS: dict[str, list[tuple[str, str, int]]] = {
    "minimum": [
        ("sessionStart", "session-start", 6),
        ("agentStop", "stop", 3),
    ],
    "medium": [
        ("sessionStart", "session-start", 6),
        ("userPromptSubmitted", "user-prompt", 6),
        ("agentStop", "stop", 3),
        ("preCompact", "flush --reason pre-compact", 3),
    ],
    "full": [
        ("sessionStart", "session-start", 6),
        ("userPromptSubmitted", "user-prompt", 6),
        ("postToolUse", "post-tool-use", 3),
        ("subagentStart", "subagent-start", 3),
        ("subagentStop", "subagent-stop", 3),
        ("agentStop", "stop", 3),
        ("preCompact", "flush --reason pre-compact", 3),
        ("sessionEnd", "session-end", 3),
    ],
}

# Documentation only — NEVER rendered (R-HST-04). The dispatcher still *accepts* these
# spellings in payloads; nothing may ever register them.
LEGACY_SPELLINGS: dict[str, str] = {
    "sessionStart": "SessionStart",
    "userPromptSubmitted": "UserPromptSubmit",
    "agentStop": "Stop",
    "preCompact": "PreCompact",
    "postToolUse": "PostToolUse",
    "subagentStart": "SubagentStart",
    "subagentStop": "SubagentStop",
    "sessionEnd": "SessionEnd",
}


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] install: {msg}")  # pythonw: no console (§6.4)


# ----------------------------------------------------------------- hooks rendering


def render_hooks(
    python_exe: str,
    dispatcher_path: str,
    coverage: str = "medium",
    *,
    hook_python_mode: str = "auto",
    platform: str | None = None,
    warnings: list[str] | None = None,
) -> dict:
    """Render the hooks.json object for the chosen coverage (DESIGN §6.1).

    One camelCase key per event (R-HST-01). On Windows the command uses the sibling
    ``pythonw.exe`` when it exists (R-PYW-01/02); elsewhere the interpreter is unchanged.
    """
    if coverage not in COVERAGE_EVENTS:
        raise ValueError(
            f"unknown hook_coverage {coverage!r}; expected one of "
            f"{sorted(COVERAGE_EVENTS)}"
        )
    events = COVERAGE_EVENTS[coverage]
    hook_py = platforms.hook_python(
        python_exe, mode=hook_python_mode, platform=platform, warnings=warnings
    )
    hooks: dict[str, Any] = {}
    exe = hook_py if " " not in hook_py else f'"{hook_py}"'
    for key, action, timeout in events:
        # F2: the harness identity is explicit in every command so telemetry and
        # configure_harness() agree even when the env override is absent. It never
        # derives a path — the dispatcher always passes data_dir_name from config.
        cmd = f'{exe} "{dispatcher_path}" {action} --harness vscode-copilot'
        hooks[key] = [{"hooks": [{"type": "command", "command": cmd, "timeout": timeout}]}]
    # Invariants asserted in code, not only in tests (DESIGN §6.1).
    assert len(hooks) == len(events)
    assert not (set(hooks) & set(LEGACY_SPELLINGS.values()))
    # F4: every action string we render must be one the dispatcher routes.
    from mem0_adapter import dispatcher as _dispatcher

    for _key, action, _timeout in events:
        assert action.split(" ", 1)[0] in _dispatcher.ACTIONS, (
            f"render_hooks: action {action!r} is not in dispatcher.ACTIONS"
        )
    return {
        MARKER_KEY: MARKER,
        "version": 1,
        "hooks": hooks,
    }


def write_hooks_file(target: Path, obj: dict, *, force: bool = False) -> dict:
    """Write the rendered hooks file. Refuse to overwrite a *different* managed file
    without ``force`` (DESIGN §17 step 5). A non-managed file is never overwritten."""
    target = Path(target)
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        # A file we cannot read as JSON, or that lacks our marker, is not provably ours:
        # never clobber it, not even with force (TC-HST-07).
        if not isinstance(existing, dict) or MARKER_KEY not in existing:
            return {"status": "refused", "reason": "not-managed",
                    "path": str(target)}  # a user's own file -> never touch
        if existing != obj and not force:
            return {"status": "refused", "reason": "exists-differs",
                    "path": str(target)}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(target)}


# ----------------------------------------------------------------- MCP registration


def _servers_key(data: dict) -> str:
    """Pick the server-map key an mcp.json actually uses (Installation-Findings D13).

    VS Code's user-level ``%APPDATA%\\Code\\User\\mcp.json`` uses ``servers`` (that is
    where the existing ``mem0-local`` server lives on this machine); other MCP clients
    use ``mcpServers``. Writing the wrong key silently produces an entry the host never
    reads. An existing key wins; a new file defaults to VS Code's ``servers``.
    """
    for key in ("servers", "mcpServers"):
        if isinstance(data.get(key), dict):
            return key
    return "servers"


def register_mcp(mcp_json_path: Path, server_name: str, server_entry: dict,
                 *, backup: bool = True) -> dict:
    """Idempotently add/replace ``server_name`` in an mcp.json ``mcpServers`` map.

    Never duplicates the entry; leaves every other server (e.g. ``mem0-local``) byte-
    identical in meaning (TC-INS-01/05). Backs up to ``<path>.<server_name>.bak``.
    """
    mcp_json_path = Path(mcp_json_path)
    if mcp_json_path.is_file():
        try:
            data = json.loads(mcp_json_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
    else:
        data = {}
    key = _servers_key(data)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        return {"status": "error", "reason": f"{key} is not an object"}

    changed = servers.get(server_name) != server_entry
    if backup and mcp_json_path.is_file():
        shutil.copy2(mcp_json_path, mcp_json_path.with_suffix(
            mcp_json_path.suffix + f".{server_name}.bak"))
    servers[server_name] = server_entry
    mcp_json_path.parent.mkdir(parents=True, exist_ok=True)
    mcp_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "added" if changed else "unchanged", "path": str(mcp_json_path)}


def unregister_mcp(mcp_json_path: Path, server_name: str) -> dict:
    """Remove only ``server_name`` from mcp.json; leave other servers untouched."""
    mcp_json_path = Path(mcp_json_path)
    if not mcp_json_path.is_file():
        return {"status": "absent"}
    try:
        data = json.loads(mcp_json_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
    servers = data.get(_servers_key(data)) or {}
    removed = servers.pop(server_name, None) is not None
    if removed:
        mcp_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "removed" if removed else "absent"}


# ----------------------------------------------------------------- config write


def write_config(data_dir: Path, params: dict) -> dict:
    """Write ``<data_dir>\\config.json`` from install params (DESIGN §17 step 4).

    Existing keys are preserved and params win, so hand-added settings the installer
    knows nothing about (``stack_topology``, a tuned ``top_k``) survive a re-install
    instead of being silently reset.
    """
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.json"
    merged: dict = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(existing, dict):
                merged = existing
        except (OSError, ValueError):
            pass  # corrupt file: fall back to writing params only
    merged.update(params)
    path.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(path)}


# ----------------------------------------------------------------- hook self-test (DESIGN §6.8)


def _parses_as_json_object(text: str) -> bool:
    """True when ``text`` is exactly one JSON object (the recall output contract)."""
    try:
        return isinstance(json.loads(text), dict)
    except (ValueError, TypeError):
        return False


def self_test_hook(hook_python_exe: str, dispatcher: Path | str, timeout: int = 10) -> dict:
    """Prove a real hook round-trip through the interpreter we are about to register.

    ``capture_output=True`` gives the child real pipes, which is exactly what the harness
    does — this is what proves stdin/stdout survive ``pythonw``. Returns a verdict dict
    (never raises) so the installer can abort and print the captured stderr; otherwise a
    ``pythonw`` startup error would stay invisible forever (R-PYW-05).
    """
    payload = {
        "hook_event_name": "SessionStart",
        "session_id": "install-self-test",
        "cwd": os.getcwd(),
        "prompt": "",
    }
    verdict: dict[str, Any] = {"ok": False, "exit": None, "stdout": "", "stderr": "", "error": ""}
    # F8 (RC-9): the self-test must never touch the real evidence DB. Run the
    # child against a throwaway data dir with its own user id, and delete the
    # dir even when the child fails or cannot be launched (S802).
    temp_dir = tempfile.mkdtemp(prefix="mem0-selftest-")
    env = os.environ.copy()
    env["MEM0_CODE_DATA_DIR"] = temp_dir
    env["MEM0_USER_ID"] = "install-self-test"
    verdict["temp_dir"] = temp_dir
    try:
        try:
            proc = subprocess.run(
                [str(hook_python_exe), str(dispatcher), "session-start"],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
                env=env,
            )
        except FileNotFoundError as exc:
            verdict["error"] = f"interpreter not found: {exc}"
            return verdict
        except subprocess.TimeoutExpired:
            verdict["error"] = f"self-test timed out after {timeout}s"
            return verdict
        except OSError as exc:
            verdict["error"] = f"cannot launch {hook_python_exe}: {exc}"
            return verdict
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        verdict["temp_cleaned"] = not Path(temp_dir).exists()

    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace")
    verdict.update(
        exit=proc.returncode,
        stdout=out[:400],
        stderr=err[:400],
        ok=proc.returncode == 0 and (out == "" or _parses_as_json_object(out)),
    )
    return verdict


def install_gate_ok(checks: list[tuple[str, bool]]) -> bool:
    """False when any named gate failed — the installer aborts on False (R-PYW-05)."""
    return all(ok for _name, ok in checks)


# ----------------------------------------------------------------- pre-flight


def pre_flight(*, qdrant_ok: bool, llm_ok: bool, venv_import_ok: bool,
               hooks_dir_ok: bool, vendor_check_ok: bool, llm_required: bool = True) -> dict:
    """Aggregate pre-flight results. Any hard failure -> ok=False (install aborts before
    writing anything, TC-INS-02). ``llm_required=False`` lets an LLM-down env proceed
    (recall/capture degrade gracefully; only extraction is unavailable)."""
    checks = {
        "qdrant": qdrant_ok,
        "llm": llm_ok,
        "venv_import": venv_import_ok,
        "hooks_dir": hooks_dir_ok,
        "vendor_check": vendor_check_ok,
    }
    hard = [k for k, v in checks.items()
            if not v and not (k == "llm" and not llm_required)]
    return {"ok": not hard, "checks": checks, "failed": hard}


# ----------------------------------------------------------------- install-state


def write_install_state(data_dir: Path, *, version: str, params: dict) -> dict:
    path = Path(data_dir) / "install-state.json"
    from datetime import datetime, timezone

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": version,
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "params": params,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(path)}


# ----------------------------------------------------------------- uninstall


def uninstall(*, hooks_file: Path, mcp_json: Path, server_name: str = "mem0-companion",
              data_dir: Path | None = None, purge_data: bool = False) -> dict:
    """Remove exactly what install wrote (DESIGN §17). Never touches the data dir
    unless ``purge_data`` (which still requires an explicit confirmation upstream)."""
    result: dict[str, Any] = {"removed": [], "skipped": []}

    hooks_file = Path(hooks_file)
    if hooks_file.is_file():
        try:
            obj = json.loads(hooks_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            obj = None
        if obj is not None and obj.get(MARKER_KEY) == MARKER:
            hooks_file.unlink()
            result["removed"].append(str(hooks_file))
        else:
            result["skipped"].append({"path": str(hooks_file), "reason": "not-managed"})

    r = unregister_mcp(mcp_json, server_name)
    result["mcp"] = r

    if data_dir is not None and purge_data:
        shutil.rmtree(Path(data_dir), ignore_errors=True)
        result["removed"].append(str(data_dir))
    elif data_dir is not None:
        result["skipped"].append({"path": str(data_dir), "reason": "data-preserved"})
    return result


# ----------------------------------------------------------------- CLI (drives install.ps1)


def _bool(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


# Names a local stack conventionally uses for "give me a configured Memory".
_FACTORY_FN_NAMES = ("get_memory", "build_memory", "make_memory", "get_mem0")


def scan_stack_factories(mem0_install: Path | str) -> list[dict[str, Any]]:
    """Find ``module:function`` candidates that look like mem0 Memory factories.

    The bootstrap that builds a configured ``Memory`` is not part of mem0 itself —
    each local stack ships its own file under its own name. Scanning the stack root
    lets the installer discover it instead of assuming one machine's layout.
    """
    import ast

    root = Path(mem0_install)
    found: list[dict[str, Any]] = []
    if not root.is_dir():
        return found
    for py in sorted(root.glob("*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _FACTORY_FN_NAMES:
                found.append({"spec": f"{py.stem}:{node.name}", "file": str(py),
                              "line": node.lineno})
    return found


def probe_stack(*, mem0_install: Path | str, factory: str) -> dict[str, Any]:
    """Verify the configured factory imports, else report what the stack offers.

    Runs inside the stack venv with the stack root importable, so it answers the
    question the adapter actually asks at runtime: can I build a Memory here?
    """
    import importlib
    import os
    import sys

    root = str(mem0_install)
    if root and os.path.isdir(root) and root not in sys.path:
        sys.path.insert(0, root)

    module_name, _, func_name = str(factory or "").partition(":")
    func_name = func_name or "get_memory"
    error = ""
    if module_name:
        try:
            module = importlib.import_module(module_name)
            target = getattr(module, func_name, None)
            if callable(target):
                return {"ok": True, "factory": f"{module_name}:{func_name}",
                        "candidates": []}
            error = f"module {module_name!r} has no callable {func_name!r}"
        except Exception as exc:  # noqa: BLE001 - report, never crash the installer
            error = f"{type(exc).__name__}: {exc}"
    else:
        error = "no factory configured"

    return {"ok": False, "factory": factory, "error": error,
            "candidates": [c["spec"] for c in scan_stack_factories(root)]}


def _json_arg(inline: str | None, path: str | None) -> Any:
    """Resolve a JSON argument given inline or via a file.

    The *-file forms exist because Windows PowerShell 5.1 strips the double quotes
    out of a JSON argument on its way to a native command (and pwsh 7 needs the
    opposite escaping), so no inline spelling is portable across both shells
    (Installation-Findings D12).
    """
    if path:
        # utf-8-sig: tolerate a BOM if a hand-written file carries one.
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if inline is None:
        raise ValueError("need either the inline JSON argument or its --*-file form")
    return json.loads(inline)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="mem0_adapter install")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pre-flight")
    p.add_argument("--qdrant"); p.add_argument("--llm"); p.add_argument("--venv")
    p.add_argument("--hooks-dir"); p.add_argument("--vendor")
    p.add_argument("--llm-required", default="true")

    p = sub.add_parser("probe-stack")
    p.add_argument("--mem0-install", required=True); p.add_argument("--factory", default="")

    p = sub.add_parser("scan-stack")
    p.add_argument("--mem0-install", required=True)

    p = sub.add_parser("render-write")
    p.add_argument("--python", required=True); p.add_argument("--dispatcher", required=True)
    p.add_argument("--coverage", default="medium"); p.add_argument("--target", required=True)
    p.add_argument("--force", default="false")
    p.add_argument("--hook-python", default="auto", choices=list(platforms.HOOK_PYTHON_MODES))

    p = sub.add_parser("register-mcp")
    p.add_argument("--mcp-json", required=True); p.add_argument("--name", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--entry"); g.add_argument("--entry-file")

    p = sub.add_parser("unregister-mcp")
    p.add_argument("--mcp-json", required=True); p.add_argument("--name", required=True)

    p = sub.add_parser("write-config")
    p.add_argument("--data-dir", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--params"); g.add_argument("--params-file")

    p = sub.add_parser("write-state")
    p.add_argument("--data-dir", required=True); p.add_argument("--version", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--params"); g.add_argument("--params-file")

    p = sub.add_parser("uninstall")
    p.add_argument("--hooks-file", required=True); p.add_argument("--mcp-json", required=True)
    p.add_argument("--name", default="mem0-companion")
    p.add_argument("--data-dir"); p.add_argument("--purge-data", default="false")

    args = ap.parse_args(argv)

    if args.cmd == "pre-flight":
        res = pre_flight(qdrant_ok=_bool(args.qdrant), llm_ok=_bool(args.llm),
                         venv_import_ok=_bool(args.venv), hooks_dir_ok=_bool(args.hooks_dir),
                         vendor_check_ok=_bool(args.vendor),
                         llm_required=_bool(args.llm_required))
    elif args.cmd == "probe-stack":
        res = probe_stack(mem0_install=args.mem0_install, factory=args.factory)
    elif args.cmd == "scan-stack":
        res = {"candidates": [c["spec"] for c in scan_stack_factories(args.mem0_install)]}
    elif args.cmd == "render-write":
        warnings: list[str] = []
        obj = render_hooks(
            args.python, args.dispatcher, coverage=args.coverage,
            hook_python_mode=args.hook_python, warnings=warnings,
        )
        res = write_hooks_file(Path(args.target), obj, force=_bool(args.force))
        # Print the resolved interpreter so a support engineer can see it without
        # guessing (DESIGN §6.3).
        res["hook_python_resolved"] = platforms.hook_python(
            args.python, mode=args.hook_python
        )
        if warnings:
            res["warnings"] = warnings
    elif args.cmd == "register-mcp":
        res = register_mcp(Path(args.mcp_json), args.name,
                           _json_arg(args.entry, args.entry_file))
    elif args.cmd == "unregister-mcp":
        res = unregister_mcp(Path(args.mcp_json), args.name)
    elif args.cmd == "write-config":
        res = write_config(Path(args.data_dir), _json_arg(args.params, args.params_file))
    elif args.cmd == "write-state":
        res = write_install_state(Path(args.data_dir), version=args.version,
                                  params=_json_arg(args.params, args.params_file))
    elif args.cmd == "uninstall":
        res = uninstall(hooks_file=Path(args.hooks_file), mcp_json=Path(args.mcp_json),
                        server_name=args.name,
                        data_dir=Path(args.data_dir) if args.data_dir else None,
                        purge_data=_bool(args.purge_data))
    else:  # pragma: no cover
        ap.error("unknown command")

    print(json.dumps(res, indent=2, sort_keys=True))
    return 0 if res.get("status") != "error" and res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
