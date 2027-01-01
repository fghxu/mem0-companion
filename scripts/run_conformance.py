#!/usr/bin/env python3
"""Conformance harness (DESIGN §18, SPEC §7) — one command per gate.

Runs a group's checks and writes a machine-readable JSON report to
``<DataDir>\\reports\\<ts>.json``; the process exit code is the gate result (0 = pass).

Each group maps to a set of pytest selectors plus inline audits. Groups:
  install  install/uninstall logic + a scratch install round-trip + network-block audit
  smoke    dispatcher payload matrix (both dialects) + recall injection + capture round-trip
  net      no-cloud audits (sync_core --audit) + loopback-only checks
  dedupe   dedupe post-pass across bands (dup-rate reported in every mode)
  fault    fault drills (Qdrant/LLM refused)            [step 13]
  perf     latency budgets                              [step 13]
  eval     full 50-question gate                        [step 14]
  mini     10-20 question mini-eval                     [step 13]

This is the single entry point the definition-of-done (SPEC §7) is measured by.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYTEST = [str(VENV_PY), "-m", "pytest", "-o", "addopts=", "-q", "--tb=short"]

# group -> pytest targets (paths under tests/). Empty list = inline-only group.
GROUPS: dict[str, list[str]] = {
    "install": ["tests/unit/test_install.py"],
    "smoke": ["tests/unit/test_dispatcher.py", "tests/integration/test_dispatcher_recall.py",
              "tests/integration/test_capture.py", "tests/unit/test_trigger.py"],
    "net": ["tests/unit/test_no_cloud.py"],
    "dedupe": ["tests/unit/test_dedupe.py", "tests/integration/test_dedupe_live.py"],
    "fault": ["tests/fault"],
    "perf": ["tests/perf"],
    "mini": ["tests/eval"],
    "eval": ["tests/eval"],
}


def _run(cmd: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600)
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode, out.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"runner error: {exc}"


def _audit_net() -> dict:
    """No-cloud audit via sync_core --audit (loopback-only)."""
    rc, out = _run([str(VENV_PY), "scripts/sync_core.py", "--audit"])
    return {"name": "no-cloud-audit", "passed": rc == 0, "detail": out.splitlines()[-1:]}


def _audit_vendor(upstream: str | None = None) -> dict:
    cmd = [str(VENV_PY), "scripts/sync_core.py", "--check"]
    if upstream:
        cmd += ["--upstream", upstream]
    rc, out = _run(cmd)
    return {"name": "vendor-drift", "passed": rc == 0, "detail": out.splitlines()[-1:]}


def run_group(group: str, *, data_dir: Path | None = None,
              upstream: str | None = None, skip_vendor_check: bool = False) -> dict:
    started = time.perf_counter()
    checks: list[dict] = []

    if group in ("net", "install"):
        checks.append(_audit_net())
    if group in ("install", "smoke", "dedupe", "fault", "perf", "mini", "eval") and not skip_vendor_check:
        checks.append(_audit_vendor(upstream))

    targets = GROUPS.get(group)
    if targets is None:
        return {"group": group, "ok": False, "error": f"unknown group {group!r}",
                "checks": checks}

    missing = [t for t in targets if not (ROOT / t).exists()]
    runnable = [t for t in targets if (ROOT / t).exists()]
    if runnable:
        rc, out = _run(PYTEST + runnable)
        checks.append({"name": f"pytest:{group}", "passed": rc == 0,
                       "summary": out.splitlines()[-1] if out else ""})
    for m in missing:
        checks.append({"name": f"pytest:{m}", "passed": False,
                       "summary": "not implemented yet (later step)"})

    ok = all(c["passed"] for c in checks)
    return {
        "group": group,
        "ok": ok,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="run_conformance.py")
    ap.add_argument("--group", required=True,
                    choices=["install", "smoke", "eval", "mini", "fault", "net", "perf", "dedupe"])
    ap.add_argument("--data-dir", help="override the data dir for the report location")
    ap.add_argument("--upstream", help="path to the mem0 fork clone for the vendor-drift gate")
    ap.add_argument("--skip-vendor-check", action="store_true",
                    help="use vendored core without requiring an upstream Git clone")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else (Path.home() / ".mem0" / "vscode-copilot-plugin")
    report = run_group(args.group, data_dir=data_dir, upstream=args.upstream,
                       skip_vendor_check=args.skip_vendor_check)

    reports = data_dir / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = reports / f"{ts}-{args.group}.json"
    out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2, sort_keys=True))
    print(f"\nreport: {out_path}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
