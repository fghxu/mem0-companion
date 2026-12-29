#!/usr/bin/env python3
"""Write all readable information stored for one Dream memory to a file.

The input is normally a Qdrant memory ID. A Dream proposal ID is also accepted
and resolved to its target memory. The ledger, provenance registries, and
Qdrant are opened read-only; nothing is modified.

By default, the report is written to dream-run-report/<memory_id>.txt under the
current working directory. Use --output-file to choose another path.

Example:
    python scripts/dream_memory_details.py 1a94f4d5-1a0c-5559-8f57-ed5bb8ae86f7
    python scripts/dream_memory_details.py '(1a94f4d5-1a0c-5559-8f57-ed5bb8ae86f7):'
    python scripts/dream_memory_details.py 1a94f4d5-1a0c-5559-8f57-ed5bb8ae86f7 --output-file scratch/details.txt
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from dream_memory_review import (
        DEFAULT_DATA_DIR,
        _connect,
        _fetch_points,
        _json_file,
        _memory_text,
        _print as _console_print,
        _proposal_json,
        _qdrant_settings,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dream_memory_review import (
        DEFAULT_DATA_DIR,
        _connect,
        _fetch_points,
        _json_file,
        _memory_text,
        _print as _console_print,
        _proposal_json,
        _qdrant_settings,
    )


def _print(text: str = "") -> None:
    _report_lines.append(str(text))


_report_lines: list[str] = []


JSON_FIELDS = {
    "applied_token",
    "conflict",
    "expected_token",
    "expected_tokens",
    "fields",
    "insert_payload",
    "ledger_after",
    "ledger_before",
    "llm_output",
    "metadata",
    "operations",
    "provenance",
    "validation",
}
UNREADABLE = object()


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("memory_id", help="Qdrant memory ID or Dream proposal ID")
    parser.add_argument("--output-file", type=Path, default=None, help="Optional report output path")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--qdrant", help="Qdrant base URL")
    parser.add_argument("--collection", help="Qdrant collection name")
    return parser.parse_args()


def _clean_id(value: str) -> str:
    value = value.strip()
    if value.startswith("("):
        value = value[1:]
    value = value.rstrip(":").rstrip(")").strip()
    return value


def _label(key: Any) -> str:
    words = str(key).replace("_", " ").split()
    result = []
    for word in words:
        lower = word.lower()
        if lower in {"id", "ids", "url", "json", "hash", "sha256", "cas"}:
            result.append(lower.upper())
        else:
            result.append(word.capitalize())
    return " ".join(result) or str(key)


def _json_key(key: Any) -> bool:
    name = str(key)
    return name in JSON_FIELDS or name.endswith("_json")


def _structured(value: Any) -> tuple[Any, bool]:
    if not isinstance(value, str):
        return value, False
    stripped = value.strip()
    if not stripped.startswith(("{", "[")):
        return value, False
    try:
        return json.loads(stripped), True
    except (TypeError, ValueError, json.JSONDecodeError):
        return UNREADABLE, True


def _scalar(value: Any) -> str:
    if value is None:
        return "None"
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    return str(value)


def _print_value(label: str, value: Any, indent: int = 2, parse_json: bool = False) -> None:
    pad = " " * indent
    if parse_json:
        parsed, was_structured = _structured(value)
        if was_structured:
            if parsed is UNREADABLE:
                _print(f"{pad}{label}: [unreadable structured value]")
            else:
                _print_value(label, parsed, indent, False)
            return
    if isinstance(value, dict):
        if not value:
            _print(f"{pad}{label}: None")
            return
        _print(f"{pad}{label}:")
        for key, item in value.items():
            _print_value(_label(key), item, indent + 2, _json_key(key))
        return
    if isinstance(value, (list, tuple)):
        if not value:
            _print(f"{pad}{label}: None")
            return
        _print(f"{pad}{label}:")
        for item in value:
            if isinstance(item, dict):
                _print(" " * (indent + 2) + "-")
                for key, child in item.items():
                    _print_value(_label(key), child, indent + 4, _json_key(key))
            elif isinstance(item, (list, tuple)):
                _print_value("-", item, indent + 2, _json_key(label))
            else:
                _print(" " * (indent + 2) + "- " + _scalar(item))
        return
    if isinstance(value, str) and "\n" in value:
        _print(f"{pad}{label}:")
        for line in value.splitlines():
            _print(" " * (indent + 2) + line)
        return
    _print(f"{pad}{label}: {_scalar(value)}")


def _print_row(title: str, row: sqlite3.Row | dict[str, Any] | None) -> None:
    _print(f"\n{title}:")
    if row is None:
        _print("  No record")
        return
    values = dict(row)
    for key, value in values.items():
        _print_value(_label(key), value, 2, _json_key(key))


def _fetch_record(base: str, collection: str, memory_id: str) -> dict[str, Any] | None:
    url = f"{base}/collections/{urllib.parse.quote(collection, safe='')}/points"
    body = json.dumps({
        "ids": [memory_id],
        "with_payload": True,
        "with_vector": True,
    }).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8", "replace"))
    except Exception as exc:
        raise SystemExit(f"Could not read Qdrant: {exc}") from None
    records = result.get("result") or []
    if not records:
        return None
    record = records[0]
    return {
        "id": str(record.get("id") or memory_id),
        "payload": record.get("payload") or {},
        "vector": record.get("vector"),
    }


def _print_vector(vector: Any) -> None:
    if vector is None:
        return
    _print("\nVector:")
    if isinstance(vector, dict):
        for name, values in vector.items():
            label = name or "default"
            if isinstance(values, dict) and "indices" in values and "values" in values:
                indices = values.get("indices") or []
                weights = values.get("values") or []
                _print(
                    f"  {label}: sparse vector with {len(indices)} indices and "
                    f"{len(weights)} weights (values omitted for readability)"
                )
            elif isinstance(values, (list, tuple)):
                _print(f"  {label}: {len(values)} dimensions (values omitted for readability)")
            else:
                _print(f"  {label}: {_scalar(values)}")
    elif isinstance(vector, (list, tuple)):
        _print(f"  Default: {len(vector)} dimensions (values omitted for readability)")
    else:
        _print(f"  {_scalar(vector)}")


def _rows(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in con.execute(sql, params).fetchall()]


def _one(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    row = con.execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def _resolve_memory(con: sqlite3.Connection, value: str) -> tuple[str, dict[str, Any] | None]:
    row = con.execute(
        "SELECT target_memory_id,proposal_json FROM dream_proposals WHERE proposal_id=?", (value,)
    ).fetchone()
    if row is None:
        return value, None
    raw = _proposal_json(row)
    target = str(row["target_memory_id"] or raw.get("target_memory_id") or value)
    return target, raw


def _related_ids(memory_id: str, lineage: list[dict], edges: list[dict], proposals: list[dict]) -> set[str]:
    ids = {memory_id}
    for row in lineage:
        ids.update(str(row.get(key) or "") for key in ("child_memory_id", "parent_memory_id"))
    for row in edges:
        ids.update(str(row.get(key) or "") for key in ("src_memory_id", "dst_memory_id"))
    for row in proposals:
        raw = _proposal_json(row)
        ids.add(str(row.get("target_memory_id") or raw.get("target_memory_id") or ""))
        for key in ("parents", "source_memory_ids", "supporting_ids"):
            value = raw.get(key) or []
            if isinstance(value, list):
                ids.update(str(item) for item in value if item)
        for operation in raw.get("operations") or []:
            if not isinstance(operation, dict):
                continue
            ids.add(str(operation.get("target_memory_id") or ""))
            ids.update(str(item) for item in operation.get("parents") or [] if item)
    ids.discard("")
    return ids


def _print_lineage(title: str, rows: list[dict], memory_id: str, related: dict[str, dict]) -> None:
    _print(f"\n{title}:")
    if not rows:
        _print("  None")
        return
    for index, row in enumerate(rows, 1):
        _print(f"  Entry {index}:")
        for key, value in row.items():
            _print_value(_label(key), value, 4, _json_key(key))
        related_id = ""
        if row.get("child_memory_id") == memory_id:
            related_id = str(row.get("parent_memory_id") or "")
        elif row.get("parent_memory_id") == memory_id:
            related_id = str(row.get("child_memory_id") or "")
        if related_id and related_id in related:
            _print_value("Related memory text", _memory_text(related[related_id]), 4)


def _print_proposal(row: dict[str, Any]) -> None:
    raw = _proposal_json(row)
    _print(f"\nProposal {row.get('proposal_id')}:")
    for key in ("run_id", "stage", "action_type", "status", "target_memory_id", "reject_rule", "reject_reason", "created_at"):
        if key in row:
            _print_value(_label(key), row[key], 2)
    for key, value in raw.items():
        if key in {"proposal_id", "run_id", "stage", "action_type", "target_memory_id", "operations"}:
            continue
        _print_value(_label(key), value, 2, _json_key(key))
    operations = raw.get("operations") or []
    if operations:
        _print("  Operations:")
        for index, operation in enumerate(operations, 1):
            if not isinstance(operation, dict):
                _print_value(f"Operation {index}", operation, 4)
                continue
            _print(f"    Operation {index}: {_scalar(operation.get('op_type') or 'unknown')}")
            for key, value in operation.items():
                if key == "op_type":
                    continue
                _print_value(_label(key), value, 6, _json_key(key))


def _registry_paths(data_dir: Path) -> list[Path]:
    paths: list[Path] = []
    primary = data_dir / "provenance.db"
    if primary.is_file():
        paths.append(primary)
    try:
        children = sorted(data_dir.parent.iterdir())
    except OSError:
        children = []
    for child in children:
        path = child / "provenance.db"
        if child.is_dir() and path.is_file() and path not in paths:
            paths.append(path)
    return paths


def _print_provenance(data_dir: Path, memory_ids: set[str]) -> None:
    _print("\nProvenance registry records (this memory and related memories):")
    found = False
    printed_sessions: set[tuple[str, str, str]] = set()
    for path in _registry_paths(data_dir):
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
        except sqlite3.Error:
            continue
        try:
            ids = sorted(memory_ids)
            memory_rows: list[dict[str, Any]] = []
            for start in range(0, len(ids), 100):
                batch = ids[start:start + 100]
                placeholders = ",".join("?" for _ in batch)
                memory_rows.extend(_rows(
                    con, f"SELECT * FROM memories WHERE memory_id IN ({placeholders})", tuple(batch)
                ))
            for memory in memory_rows:
                found = True
                _print(f"\n  Registry: {path}")
                for key, value in memory.items():
                    _print_value(_label(key), value, 4, _json_key(key))
                machine_id = str(memory.get("machine_id") or "")
                session_id = str(memory.get("session_id") or "")
                session_key = (str(path), machine_id, session_id)
                if session_key not in printed_sessions:
                    printed_sessions.add(session_key)
                    session = _one(
                        con,
                        "SELECT * FROM sessions WHERE machine_id=? AND session_id=?",
                        (machine_id, session_id),
                    )
                    if session is not None:
                        _print("    Source session:")
                        for key, value in session.items():
                            _print_value(_label(key), value, 6, _json_key(key))
                    machine = _one(con, "SELECT * FROM machines WHERE id=?", (machine_id,))
                    if machine is not None:
                        _print("    Machine:")
                        for key, value in machine.items():
                            _print_value(_label(key), value, 6, _json_key(key))
            for table, sql, params in (
                ("Tombstones", "SELECT * FROM tombstones WHERE memory_id IN (%s)" % ",".join("?" for _ in ids), tuple(ids)),
                ("Duplicate marks", "SELECT * FROM dup_marks WHERE memory_id IN (%s) OR dup_of IN (%s)" % (",".join("?" for _ in ids), ",".join("?" for _ in ids)), tuple(ids + ids)),
            ):
                if not ids:
                    continue
                for row in _rows(con, sql, params):
                    found = True
                    _print(f"\n  {table} in {path}:")
                    for key, value in row.items():
                        _print_value(_label(key), value, 4, _json_key(key))
        finally:
            con.close()
    if not found:
        _print("  No provenance registry rows found for this memory or its related memories.")


def main() -> int:
    args = _args()
    requested = _clean_id(args.memory_id)
    if not requested:
        raise SystemExit("Memory ID is required")
    config = _json_file(args.data_dir / "config.json")
    ledger = args.ledger
    if ledger is None:
        shared = config.get("shared_dir")
        ledger = Path(str(shared)) / "memory-ledger.db" if shared else args.data_dir.parent / "shared" / "memory-ledger.db"
    base, collection = _qdrant_settings(args.data_dir, config, args.qdrant, args.collection)

    con = _connect(ledger)
    try:
        memory_id, resolved_proposal = _resolve_memory(con, requested)
        record = _fetch_record(base, collection, memory_id)
        payload = (record or {}).get("payload") or {}
        state = _one(con, "SELECT * FROM memory_state WHERE memory_id=?", (memory_id,))
        artifact = _one(con, "SELECT * FROM dream_artifacts WHERE memory_id=?", (memory_id,))
        lineage = _rows(
            con,
            "SELECT * FROM dream_lineage WHERE child_memory_id=? OR parent_memory_id=? ORDER BY created_at,rowid",
            (memory_id, memory_id),
        )
        edges = _rows(
            con,
            "SELECT * FROM memory_edges WHERE src_memory_id=? OR dst_memory_id=? ORDER BY created_at,src_memory_id,dst_memory_id",
            (memory_id, memory_id),
        )
        encounters = _rows(
            con, "SELECT * FROM memory_encounters WHERE memory_id=? ORDER BY seen_at,id", (memory_id,)
        )
        proposals = _rows(
            con,
            "SELECT * FROM dream_proposals WHERE target_memory_id=? OR proposal_json LIKE ? ORDER BY created_at,proposal_id",
            (memory_id, f"%{memory_id}%"),
        )
        journal = _rows(
            con,
            "SELECT * FROM dream_journal WHERE target_memory_id=? OR proposal_id IN ("
            "SELECT proposal_id FROM dream_proposals WHERE target_memory_id=? OR proposal_json LIKE ?) "
            "ORDER BY run_id,seq",
            (memory_id, memory_id, f"%{memory_id}%"),
        )
        related_ids = _related_ids(memory_id, lineage, edges, proposals)
        related: dict[str, dict[str, Any]] = {}
        for value in sorted(related_ids):
            if value == memory_id:
                related[value] = payload
                continue
            try:
                points = _fetch_points(base, collection, [value])
                if value in points:
                    related[value] = points[value]
            except SystemExit:
                continue
    finally:
        con.close()

    _print(f"Memory ID: {memory_id}")
    if resolved_proposal is not None:
        _print(f"Resolved from proposal ID: {requested}")
    _print("\nMemory text:")
    _print(_memory_text(payload) or "[no readable text]")

    _print("\nQdrant payload:")
    if record is None:
        _print("  Memory not found in Qdrant")
    else:
        for key, value in payload.items():
            if key in {"data", "memory", "text"}:
                continue
            _print_value(_label(key), value, 2, _json_key(key))
        if not payload:
            _print("  No payload fields")
        _print_vector(record.get("vector"))

    _print_row("Ledger state", state)
    _print_row("Dream artifact", artifact)
    _print_lineage("Parent and child lineage", lineage, memory_id, related)
    _print_lineage("Memory edges", edges, memory_id, related)

    _print("\nEncounters:")
    if not encounters:
        _print("  None")
    for encounter in encounters:
        _print_row("Encounter", encounter)

    _print("\nRelated Dream proposals:")
    if not proposals:
        _print("  None")
    for proposal in proposals:
        _print_proposal(proposal)

    _print("\nDream journal entries:")
    if not journal:
        _print("  None")
    for entry in journal:
        _print_row(f"Journal entry {entry.get('run_id')} seq {entry.get('seq')}", entry)

    _print_provenance(args.data_dir, related_ids)

    output_path = args.output_file or Path.cwd() / "dream-run-report" / f"{memory_id}.txt"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(_report_lines).rstrip() + "\n", encoding="utf-8")
    _console_print(f"Wrote {output_path}")
    _console_print(f"Memory ID: {memory_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
