"""TC-ARC-09 (smoke) — archive restore path, resolving SPEC §9 V7.

V7 asked: does `copilot sessions import <archive>` accept the archived transcript?

VERIFIED 2026-12-08: NO for the raw byte-identical `events.jsonl` archive. The CLI
expects a *semantic-session* JSONL (first record = a session header; record types
differ from the harness event stream). Importing a real archived events.jsonl fails
with `missing_session_header` + `unsupported_record_type` for every event.

Consequences (consistent with ADR-003, decision A):
- The archive is the source of truth for the **viewer** (the guaranteed reopen path),
  not for CLI import.
- Live reopen stays `copilot --resume <id>` against the harness store (session id is
  surfaced by the viewer / recall output).
- A raw->semantic converter would be required to make archived-only (phase-2) sessions
  CLI-importable; that is out of scope for phase 1 (no CLI `export` exists to derive
  the target schema from). V10 (import forks vs preserves id) is therefore BLOCKED on
  that converter.

This test pins the verified reality as a regression guard: if a future Copilot build
starts accepting raw events.jsonl, this test fails and we re-verify V7/V10.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mem0_adapter.archive import ArchiveStore
from mem0_adapter.config import load_config

REPO = Path(__file__).resolve().parents[2]
REAL = Path.home() / ".copilot" / "session-state"


def _copilot():
    return shutil.which("copilot")


pytestmark = pytest.mark.skipif(_copilot() is None, reason="copilot CLI not on PATH")


def test_arc_09_archive_is_valid_jsonl_and_cli_import_rejects_raw(tmp_path):
    # pick a small real session, read-only
    candidates = sorted(
        (d for d in REAL.iterdir() if (d / "events.jsonl").is_file()),
        key=lambda d: (d / "events.jsonl").stat().st_size,
    )
    assert candidates, "no real sessions to test against"
    src_dir = candidates[0]
    live = src_dir / "events.jsonl"

    cfg = load_config(data_dir=tmp_path / "cfg", env={})
    store = ArchiveStore(cfg, machine_id="smoke-machine")
    size = live.stat().st_size
    res = store.append(src_dir.name, live, 0, size,
                       meta={"origin": "live", "parser": "copilot-events", "parser_version": "1"})
    assert res["status"] == "ok"
    arc = store._events_path(src_dir.name)

    # archived copy is valid JSONL (viewer-consumable)
    lines = arc.read_text(encoding="utf-8", errors="replace").splitlines()
    assert lines and all(json.loads(l) for l in lines if l.strip())

    # V7: CLI import of the raw archive is rejected (semantic-session format required)
    r = subprocess.run(
        [_copilot(), "sessions", "import", "--dry-run", "--output", "json", str(arc)],
        capture_output=True, text=True, timeout=60,
    )
    try:
        report = json.loads(r.stdout)
    except ValueError:
        pytest.skip(f"copilot import produced no JSON: {r.stdout[:200]}")
    assert report.get("dryRun") is True
    # If a future build accepts raw events, this assertion fails -> re-verify V7/V10.
    assert report.get("ok") is False, (
        "V7 changed: raw events.jsonl is now importable — re-verify V7/V10 and update "
        "DESIGN §10 restoration path."
    )
    codes = {d.get("code") for d in report.get("diagnostics", [])}
    assert "missing_session_header" in codes or "unsupported_record_type" in codes
