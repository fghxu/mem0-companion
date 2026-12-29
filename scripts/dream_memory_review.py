#!/usr/bin/env python3
"""Print a Dream memory and its direct parent memories as readable text.

The input can be a dream_proposals.proposal_id or a Qdrant memory ID.
The ledger and Qdrant are only read; no files or memories are changed.

Example:
    python scripts/dream_memory_review.py 01f25b8607fef4d4ef9f4b1ce61319118b40db794e9f6f5794736e0e279df87f
    python scripts/dream_memory_review.py 59886a23fc434bb35a86fef747f1d4cc04244570c645bdb5cd3d385faa80d269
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


DEFAULT_DATA_DIR = Path.home() / ".mem0" / "vscode-copilot-plugin"
DEFAULT_LEDGER = Path.home() / ".mem0" / "shared" / "memory-ledger.db"


def _print(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("utf-8", "replace").decode("utf-8", "replace"))


def _json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _proposal_json(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {}
    try:
        value = json.loads(row["proposal_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"Dream ledger not found: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _qdrant_settings(
    data_dir: Path,
    config: dict[str, Any],
    qdrant_override: str | None,
    collection_override: str | None,
) -> tuple[str, str]:
    settings: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 6333,
        "collection": "mem0",
        "base_url": "",
    }
    install = config.get("mem0_install")
    if install:
        stack = _json_file(Path(str(install)) / "config.json")
        store = (stack.get("vector_store") or {}).get("config") or {}
        for key, value in (
            ("host", store.get("host")),
            ("port", store.get("port")),
            ("collection", store.get("collection_name")),
        ):
            if value not in (None, ""):
                settings[key] = value
    overrides = config.get("stack_topology") or {}
    if isinstance(overrides, dict):
        for key in settings:
            value = overrides.get(key)
            if value not in (None, ""):
                settings[key] = value
    if qdrant_override:
        settings["base_url"] = qdrant_override
    if collection_override:
        settings["collection"] = collection_override
    base = str(settings.get("base_url") or "").rstrip("/")
    if not base:
        base = f"http://{settings.get('host') or '127.0.0.1'}:{settings.get('port') or 6333}"
    return base, str(settings.get("collection") or "mem0")


def _fetch_points(base: str, collection: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    url = (
        f"{base}/collections/{urllib.parse.quote(collection, safe='')}"
        "/points"
    )
    body = json.dumps({
        "ids": ids,
        "with_payload": True,
        "with_vector": False,
    }).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8", "replace"))
    except Exception as exc:
        raise SystemExit(f"Could not read Qdrant: {exc}") from None
    records = result.get("result") or []
    if not isinstance(records, list):
        raise SystemExit("Could not read Qdrant: unexpected response")
    return {
        str(record["id"]): record.get("payload") or {}
        for record in records
        if isinstance(record, dict) and record.get("id") is not None
    }


def _memory_text(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    for key in ("data", "memory", "text"):
        value = payload.get(key)
        if value:
            return str(value)
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        for key in ("data", "memory", "text"):
            value = metadata.get(key)
            if value:
                return str(value)
    return ""


def _target_and_proposal_parents(
    con: sqlite3.Connection, value: str
) -> tuple[str, list[str], str]:
    row = con.execute(
        "SELECT * FROM dream_proposals WHERE proposal_id=?", (value,)
    ).fetchone()
    if row is None:
        return value, [], ""
    raw = _proposal_json(row)
    target = str(row["target_memory_id"] or raw.get("target_memory_id") or "")
    parents: list[str] = []
    for key in ("parents", "source_memory_ids", "supporting_ids"):
        value = raw.get(key) or []
        if isinstance(value, list):
            parents.extend(str(item) for item in value if item)
    for operation in raw.get("operations") or []:
        if isinstance(operation, dict):
            parents.extend(str(item) for item in operation.get("parents") or [] if item)
    action = str(row["action_type"] or "")
    if action == "SUPERSEDE":
        parents = [item for item in dict.fromkeys(parents) if item != target]
    return target, list(dict.fromkeys(parents)), action


def _parent_ids(con: sqlite3.Connection, target: str, proposal_parents: list[str]) -> list[str]:
    parents = list(dict.fromkeys(proposal_parents))
    seen = set(parents)
    rows = con.execute(
        "SELECT parent_memory_id FROM dream_lineage "
        "WHERE child_memory_id=? ORDER BY rowid",
        (target,),
    ).fetchall()
    for row in rows:
        parent = str(row["parent_memory_id"] or "")
        if parent and parent not in seen:
            parents.append(parent)
            seen.add(parent)
    return parents


def _print_text(label: str, text: str) -> None:
    _print(f"{label}:")
    _print(text if text else "[no readable text]")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", help="Dream proposal ID or Qdrant memory ID")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--qdrant", help="Qdrant base URL, for example http://127.0.0.1:6333")
    parser.add_argument("--collection", help="Qdrant collection name")
    args = parser.parse_args()

    config = _json_file(args.data_dir / "config.json")
    ledger = args.ledger
    if ledger is None:
        shared = config.get("shared_dir")
        ledger = Path(str(shared)) if shared else args.data_dir.parent / "shared" / "memory-ledger.db"
    base, collection = _qdrant_settings(args.data_dir, config, args.qdrant, args.collection)

    con = _connect(ledger)
    try:
        target, proposal_parents, action = _target_and_proposal_parents(con, args.id)
        if not target:
            raise SystemExit("The proposal has no target memory ID")
        parent_ids = _parent_ids(con, target, proposal_parents)
    finally:
        con.close()

    points = _fetch_points(base, collection, [target, *parent_ids])
    payload = points.get(target)
    if payload is None:
        raise SystemExit(f"Memory not found in Qdrant: {target}")
    is_synthesis = action == "SYNTHESIS" or payload.get("dream_kind") == "synthesis"
    _print_text("Synthesized memory" if is_synthesis else "Memory", _memory_text(payload))
    if not parent_ids:
        _print("")
        _print("Parent memories:")
        _print("No parent memories recorded.")
        return 0
    for index, parent_id in enumerate(parent_ids, 1):
        _print("")
        _print_text(f"Parent {index}", _memory_text(points.get(parent_id)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
