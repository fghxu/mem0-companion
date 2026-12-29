#!/usr/bin/env python3
"""Add readable memory and parent text to a Dream applied-proposal report.

Example:
    python scripts/dream_applied_analysis.py \
        scratch/dream-run-report/dream-20261229T002748Z-2e975e-applied.txt

The input report is copied with readable text and memory IDs inserted after each proposal ID.
By default, the output is written beside the input with -analysis before the extension.
Use --output-file to choose a different output path.
The ledger and Qdrant are only read.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

try:
    from dream_memory_review import (
        DEFAULT_DATA_DIR,
        _connect,
        _fetch_points,
        _json_file,
        _memory_text,
        _parent_ids,
        _proposal_json,
        _qdrant_settings,
        _target_and_proposal_parents,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dream_memory_review import (
        DEFAULT_DATA_DIR,
        _connect,
        _fetch_points,
        _json_file,
        _memory_text,
        _parent_ids,
        _proposal_json,
        _qdrant_settings,
        _target_and_proposal_parents,
    )


ID_PATTERN = re.compile(
    r"(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_file", type=Path, help="Applied report from dream_run_report.py")
    parser.add_argument("--output-file", type=Path, default=None, help="Optional output report path")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--qdrant", help="Qdrant base URL")
    parser.add_argument("--collection", help="Qdrant collection name")
    return parser.parse_args()


def _ledger_path(args: argparse.Namespace, config: dict[str, Any]) -> Path:
    if args.ledger is not None:
        return args.ledger
    shared = config.get("shared_dir")
    if shared:
        return Path(str(shared)) / "memory-ledger.db"
    return args.data_dir.parent / "shared" / "memory-ledger.db"


def _is_id(line: str) -> bool:
    return ID_PATTERN.fullmatch(line.strip()) is not None


def _load_records(con, ids: list[str]) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for value in ids:
        target, proposal_parents, action = _target_and_proposal_parents(con, value)
        parents = _parent_ids(con, target, proposal_parents) if target else []
        superseded_by = ""
        if action == "SUPERSEDE":
            row = con.execute(
                "SELECT proposal_json FROM dream_proposals WHERE proposal_id=?", (value,)
            ).fetchone()
            raw = _proposal_json(row) if row is not None else {}
            superseded_by = str((raw.get("fields") or {}).get("superseded_by") or "")
        records[value] = {
            "target": target,
            "parents": parents,
            "action": action,
            "superseded_by": superseded_by,
        }
    return records


def _fetch_all_points(base: str, collection: str, records: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    ids: list[str] = []
    for record in records.values():
        ids.append(record["target"])
        ids.extend(record["parents"])
        if record.get("superseded_by"):
            ids.append(record["superseded_by"])
    ids = list(dict.fromkeys(value for value in ids if value))
    points: dict[str, dict[str, Any]] = {}
    for value in ids:
        try:
            points.update(_fetch_points(base, collection, [value]))
        except SystemExit:
            # Orientation and other logical targets are not Qdrant point IDs.
            continue
    return points


def _append_text(lines: list[str], text: str) -> None:
    lines.extend(text.splitlines() or [""])


def _details(record: dict[str, Any], points: dict[str, dict[str, Any]]) -> list[str]:
    target = record["target"]
    payload = points.get(target)
    is_synthesis = record["action"] == "SYNTHESIS" or bool(
        payload and payload.get("dream_kind") == "synthesis"
    )
    label = "Synthesized memory" if is_synthesis else "Memory"
    if payload is None:
        text = "[memory not found]"
    else:
        text = _memory_text(payload) or "[no readable text]"
    lines = [f"{label} ({target}):"]
    _append_text(lines, text)

    parents = record["parents"]
    if not parents:
        lines.extend(["", "Parent memories:", "No parent memories recorded."])
        if record.get("superseded_by"):
            lines.extend(["", f"Superseded by ({record['superseded_by']}):"])
            correction = points.get(record["superseded_by"])
            correction_text = _memory_text(correction) if correction else "[correction memory not found]"
            _append_text(lines, correction_text or "[no readable text]")
        return lines
    for index, parent_id in enumerate(parents, 1):
        parent_payload = points.get(parent_id)
        if parent_payload is None:
            parent_text = "[parent memory not found]"
        else:
            parent_text = _memory_text(parent_payload) or "[no readable text]"
        lines.extend(["", f"Parent {index} ({parent_id}):"])
        _append_text(lines, parent_text)
    return lines


def _render(input_text: str, records: dict[str, dict[str, Any]], points: dict[str, dict[str, Any]]) -> tuple[str, int]:
    lines = input_text.splitlines()
    id_indexes = [index for index, line in enumerate(lines) if _is_id(line)]
    if not id_indexes:
        raise SystemExit("No proposal or memory IDs found in the input report")
    id_set = set(id_indexes)
    last_id_index = id_indexes[-1]
    output: list[str] = []
    for index, line in enumerate(lines):
        output.append(line)
        if index not in id_set:
            continue
        value = line.strip()
        output.extend(_details(records[value], points))
        if index != last_id_index:
            output.extend(["", "--------", ""])
    return "\n".join(output) + "\n", len(id_indexes)


def main() -> int:
    args = _args()
    input_path = args.input_file
    if not input_path.is_file():
        raise SystemExit(f"Input report not found: {input_path}")
    input_text = input_path.read_text(encoding="utf-8")
    ids = list(dict.fromkeys(
        line.strip() for line in input_text.splitlines() if _is_id(line)
    ))
    config = _json_file(args.data_dir / "config.json")
    ledger = _ledger_path(args, config)
    base, collection = _qdrant_settings(args.data_dir, config, args.qdrant, args.collection)
    con = _connect(ledger)
    try:
        records = _load_records(con, ids)
    finally:
        con.close()
    points = _fetch_all_points(base, collection, records)
    rendered, count = _render(input_text, records, points)
    output_path = args.output_file or input_path.with_name(
        f"{input_path.stem}-analysis{input_path.suffix}"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(rendered)
    print(f"Wrote {output_path}")
    print(f"Analyzed {count} IDs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
