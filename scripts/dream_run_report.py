#!/usr/bin/env python3
"""Write read-only proposal reports for one Dream run.

Example:
    python scripts/dream_run_report.py \
        --run-id dream-20261229T002748Z-2e975e \
        --output-dir scratch/dream-run-report

The ledger is opened read-only. The two text reports contain proposal IDs,
one per line, rather than JSON or memory contents.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any


DEFAULT_LEDGER = Path.home() / ".mem0" / "shared" / "memory-ledger.db"

APPLIED_GROUPS = (
    ("Category updates", {"CATEGORY"}),
    ("Ledger-only updates", {"LEDGER_ONLY"}),
    ("Verification updates", {"VERIFY"}),
    ("Synthesized-memory inserts", {"SYNTHESIS"}),
    ("Correction insert", {"CORRECTION"}),
    ("Supersede update", {"SUPERSEDE"}),
    ("Orientation-index write", {"ORIENTATION"}),
)


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="Dream run ID to report")
    parser.add_argument("--output-dir", required=True, type=Path, help="Directory for the two text reports")
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER, help="Path to memory-ledger.db")
    return parser.parse_args()


def _connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"Dream ledger not found: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in con.execute(sql, params).fetchall()]


def _validation_status(proposal: dict[str, Any]) -> str:
    try:
        raw = json.loads(proposal.get("proposal_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return ""
    validation = raw.get("validation") or {}
    return str(validation.get("status") or "")


def _add_group(lines: list[str], title: str, ids: set[str] | list[str]) -> None:
    ordered = sorted(ids)
    lines.extend(["", f"{title} ({len(ordered)})"])
    lines.extend(ordered)


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _run_metadata(run: dict[str, Any]) -> list[str]:
    return [
        "",
        f"Run ID: {run['run_id']}",
        f"Status: {run['status']}",
        f"Mode: {run['mode']}",
        f"Started: {run['started_at']}",
        f"Completed: {run['completed_at']}",
        "ID lists below contain proposal_id values, one per line.",
    ]


def main() -> int:
    args = _args()
    con = _connect(args.ledger)
    try:
        runs = _rows(con, "SELECT * FROM dream_runs WHERE run_id=? ORDER BY started_at DESC", (args.run_id,))
        if not runs:
            raise SystemExit(f"Dream run not found: {args.run_id}")
        if len(runs) > 1:
            raise SystemExit(f"Dream run ID is not unique: {args.run_id}")
        run = runs[0]
        user_id = run["user_id"]
        proposals = _rows(
            con,
            "SELECT * FROM dream_proposals WHERE run_id=? AND user_id=?",
            (args.run_id, user_id),
        )
        journal = _rows(
            con,
            "SELECT * FROM dream_journal WHERE run_id=? AND user_id=?",
            (args.run_id, user_id),
        )
    finally:
        con.close()

    by_id = {str(p["proposal_id"]): p for p in proposals}
    applied_journal = [row for row in journal if row["status"] == "APPLIED"]
    journal_applied_ids = {
        str(row["proposal_id"]) for row in applied_journal if row["proposal_id"]
    }
    database_applied_ids = {
        str(p["proposal_id"]) for p in proposals if p["status"] == "APPLIED"
    }
    applied_ids = journal_applied_ids | database_applied_ids
    applied_proposals = [by_id[value] for value in applied_ids if value in by_id]
    unknown_applied_ids = applied_ids - set(by_id)

    validation_rejected = [
        p for p in proposals
        if p["status"] == "REJECTED" and _validation_status(p) == "REJECTED"
    ]
    validation_rejected_ids = {str(p["proposal_id"]) for p in validation_rejected}
    validated_non_write = [
        p for p in proposals
        if p["status"] == "VALIDATED" and str(p["proposal_id"]) not in applied_ids
    ]
    validated_non_write_ids = {str(p["proposal_id"]) for p in validated_non_write}
    reflection_memos = [p for p in validated_non_write if p["action_type"] == "MEMO"]
    reflection_memo_ids = {str(p["proposal_id"]) for p in reflection_memos}
    other_non_write_ids = validated_non_write_ids - reflection_memo_ids

    classified_ids = applied_ids | validation_rejected_ids | validated_non_write_ids
    other_status_ids = {
        str(p["proposal_id"]) for p in proposals
        if str(p["proposal_id"]) not in classified_ids
    }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    safe_run_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", args.run_id)
    proposal_path = args.output_dir / f"{safe_run_id}-proposals.txt"
    applied_path = args.output_dir / f"{safe_run_id}-applied.txt"

    proposal_lines = [
        "Summary",
        f"- {len(proposals)} proposals created",
        f"- {len(applied_journal)} operations applied",
        f"- {len(validation_rejected)} proposals rejected during validation",
        f"- {len(validated_non_write)} validated non-write proposals, including {len(reflection_memos)} reflection memos",
        *_run_metadata(run),
        "",
        f"Applied journal operations: {len(applied_journal)}",
        f"Applied proposal IDs: {len(applied_ids)}",
    ]
    _add_group(proposal_lines, "Created proposals", {str(p["proposal_id"]) for p in proposals})
    _add_group(proposal_lines, "Applied proposals", applied_ids)
    _add_group(proposal_lines, "Rejected during validation", validation_rejected_ids)
    _add_group(proposal_lines, "Validated non-write proposals", validated_non_write_ids)
    _add_group(proposal_lines, "Reflection memos", reflection_memo_ids)
    _add_group(proposal_lines, "Other validated non-write proposals", other_non_write_ids)
    if other_status_ids:
        _add_group(proposal_lines, "Other proposal statuses", other_status_ids)
    if unknown_applied_ids:
        _add_group(proposal_lines, "Applied IDs missing from dream_proposals", unknown_applied_ids)
    _write(proposal_path, proposal_lines)

    grouped: dict[str, set[str]] = {}
    assigned_ids: set[str] = set()
    for title, actions in APPLIED_GROUPS:
        ids = {
            str(p["proposal_id"]) for p in applied_proposals
            if p["action_type"] in actions
        }
        grouped[title] = ids
        assigned_ids.update(ids)
    other_applied_ids = {
        str(p["proposal_id"]) for p in applied_proposals
    } - assigned_ids

    applied_lines = ["Summary"]
    for title, _actions in APPLIED_GROUPS:
        applied_lines.append(f"- {len(grouped[title])} {title.lower()}")
    if other_applied_ids:
        applied_lines.append(f"- {len(other_applied_ids)} other applied proposals")
    if unknown_applied_ids:
        applied_lines.append(f"- {len(unknown_applied_ids)} applied IDs missing from dream_proposals")
    applied_lines.extend(_run_metadata(run))
    applied_lines.extend([
        "",
        f"Applied journal operations: {len(applied_journal)}",
        f"Applied proposal IDs: {len(applied_ids)}",
    ])
    for title, _actions in APPLIED_GROUPS:
        _add_group(applied_lines, title, grouped[title])
    if other_applied_ids:
        _add_group(applied_lines, "Other applied proposals", other_applied_ids)
    if unknown_applied_ids:
        _add_group(applied_lines, "Applied IDs missing from dream_proposals", unknown_applied_ids)
    _write(applied_path, applied_lines)

    print(f"Wrote {proposal_path}")
    print(f"Wrote {applied_path}")
    print(
        f"Created={len(proposals)} applied_operations={len(applied_journal)} "
        f"validation_rejected={len(validation_rejected)} "
        f"validated_non_write={len(validated_non_write)} reflection_memos={len(reflection_memos)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
