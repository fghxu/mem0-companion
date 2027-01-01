"""Transactional Dream commit primitives.

Qdrant writes happen under the write lock.  SQLite ledger changes and journal
status transitions share one transaction per micro-batch.  The journal stores
field-level before/after images so crash recovery never has to guess.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import ledger as ledger_columns
from mem0_adapter import locks, payload_ops
from mem0_adapter.dream import DREAM_PIPELINE_VERSION


def _diagnostic(value) -> str:
    from mem0_adapter.dream import llm

    return llm._diagnostic(value)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def prune_recovery_artifacts(cfg, led, client) -> list[str]:
    dream = getattr(cfg, "dream", {}) or {}
    retention = int(dream.get("snapshot_retention_count", 5))
    runs = rows(led.con.execute(
        "SELECT run_id,qdrant_snapshot_name,ledger_backup_path FROM dream_runs "
        "WHERE user_id=? AND qdrant_snapshot_name IS NOT NULL "
        "ORDER BY started_at DESC,run_id DESC",
        (led.user_id,),
    ))
    pruned = []
    for run in reversed(runs[retention:]):
        name = str(run["qdrant_snapshot_name"])
        try:
            client.delete_snapshot(name)
            pruned.append(name)
        except Exception as exc:
            # A 404 means Qdrant no longer holds this snapshot, so retrying can never succeed.
            if not (isinstance(exc, urllib.error.HTTPError) and exc.code == 404):
                from mem0_adapter.dream import runctl

                runctl._write_log(cfg, "dream_snapshot_delete_failed", run_id=run["run_id"], error=_diagnostic(exc))
                continue
        led.con.execute(
            "UPDATE dream_runs SET qdrant_snapshot_name=NULL WHERE run_id=? AND user_id=?",
            (run["run_id"], led.user_id),
        )
        backup_path = run.get("ledger_backup_path") or str(
            Path(cfg.shared_dir) / "dream" / "backups" / f"memory-ledger-{run['run_id']}.db"
        )
        if backup_path:
            try:
                Path(backup_path).unlink(missing_ok=True)
            except OSError as exc:
                from mem0_adapter.dream import runctl

                runctl._write_log(cfg, "dream_backup_delete_failed", run_id=run["run_id"], error=_diagnostic(exc))
    return pruned


# Stage 2 is split into deterministic, fast-tier and smart-tier passes.  Keep
# the legacy umbrella stage after its more specific passes, and before Stage 3.
STAGE_ORDER = {
    "2A": 0, "2B": 1, "2C": 2, "2": 3,
    "3": 4, "5": 5, "6": 6, "8": 7, "7A": 8,
}


def stage_priority(stage) -> int:
    return STAGE_ORDER.get(str(stage), 99)


def rows(cursor) -> list[dict]:
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def row(con: sqlite3.Connection, table: str, user_id: str, memory_id: str) -> dict | None:
    found = con.execute(f"SELECT * FROM {table} WHERE user_id=? AND memory_id=?", (user_id, memory_id)).fetchone()
    if found is None:
        return None
    names = [item[0] for item in con.execute(f"SELECT * FROM {table} LIMIT 0").description]
    return dict(zip(names, found))


def state_image(con: sqlite3.Connection, user_id: str, memory_id: str) -> dict | None:
    found = con.execute("SELECT * FROM memory_state WHERE user_id=? AND memory_id=?", (user_id, memory_id)).fetchone()
    if found is None:
        return None
    names = [item[0] for item in con.execute("SELECT * FROM memory_state LIMIT 0").description]
    return dict(zip(names, found))


def artifact_image(con: sqlite3.Connection, user_id: str, memory_id: str) -> dict | None:
    found = con.execute("SELECT * FROM dream_artifacts WHERE user_id=? AND memory_id=?", (user_id, memory_id)).fetchone()
    if found is None:
        return None
    names = [item[0] for item in con.execute("SELECT * FROM dream_artifacts LIMIT 0").description]
    return dict(zip(names, found))


def lineage_images(con: sqlite3.Connection, user_id: str, memory_id: str) -> list[dict]:
    return rows(con.execute("SELECT * FROM dream_lineage WHERE user_id=? AND child_memory_id=?", (user_id, memory_id)))


def _image(con: sqlite3.Connection, table: str, where: str, args: tuple) -> dict | None:
    cursor = con.execute(f"SELECT * FROM {table} WHERE {where}", args)
    found = cursor.fetchone()
    if found is None:
        return None
    return dict(zip([item[0] for item in cursor.description], found))


def _encounter_identity(encounter: dict, memory_id: str) -> tuple:
    return (
        str(encounter.get("memory_id") or memory_id),
        str(encounter.get("machine_id") or "dream"),
        str(encounter.get("session_id") or "dream"),
        str(encounter.get("encounter_source") or encounter.get("source") or "dream_merge"),
    )


def ledger_images(con: sqlite3.Connection, user_id: str, memory_id: str, changes: dict | None = None) -> dict:
    """Capture every ledger row that an operation can create or replace."""
    changes = changes or {}
    images = {
        "images_version": 2,
        "memory_state": state_image(con, user_id, memory_id),
        "dream_artifacts": artifact_image(con, user_id, memory_id),
        "dream_lineage": lineage_images(con, user_id, memory_id),
        "memory_encounters": [],
        "memory_edges": [],
        "dream_open_questions": [],
        "dream_topic_pages": [],
    }
    for encounter in changes.get("encounters") or []:
        mid, machine, session, source = _encounter_identity(encounter, memory_id)
        found = _image(
            con, "memory_encounters",
            "user_id=? AND memory_id=? AND machine_id=? AND session_id=? AND encounter_source=?",
            (user_id, mid, machine, session, source),
        )
        if found is not None:
            images["memory_encounters"].append(found)
    for edge in changes.get("edges") or []:
        src = str(edge.get("src_memory_id") or memory_id)
        found = _image(
            con, "memory_edges",
            "user_id=? AND src_memory_id=? AND relation=? AND dst_memory_id=?",
            (user_id, src, edge["relation"], edge["dst_memory_id"]),
        )
        if found is not None:
            images["memory_edges"].append(found)
    for question in changes.get("open_questions") or []:
        found = _image(
            con, "dream_open_questions", "question_id=? AND user_id=?",
            (question["question_id"], user_id),
        )
        if found is not None:
            images["dream_open_questions"].append(found)
    for page in changes.get("topic_pages") or []:
        found = _image(
            con, "dream_topic_pages", "slug=? AND user_id=?", (page["slug"], user_id),
        )
        if found is not None:
            images["dream_topic_pages"].append(found)
    return images


def _restore_rows(con: sqlite3.Connection, table: str, images: list[dict]) -> None:
    for image in images:
        columns = list(image)
        assignments = ",".join(f"{key}=excluded.{key}" for key in columns if key not in ("user_id",))
        conflict = "question_id" if table == "dream_open_questions" else "user_id,slug" if table == "dream_topic_pages" else None
        if table == "memory_encounters":
            conflict = "user_id,memory_id,machine_id,session_id,encounter_source"
        elif table == "memory_edges":
            conflict = "user_id,src_memory_id,relation,dst_memory_id"
        if conflict:
            conflict_columns = conflict.split(",")
            assignments = ",".join(
                f"{key}=excluded.{key}" for key in columns if key not in conflict_columns
            )
            sql = (
                f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)}) "
                f"ON CONFLICT({conflict}) DO UPDATE SET {assignments}"
            )
        else:
            sql = f"INSERT OR REPLACE INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)})"
        con.execute(sql, tuple(image[key] for key in columns))


def _restore_ledger_images(
    con: sqlite3.Connection, user_id: str, memory_id: str, before: dict, after: dict,
    run_id: str | None = None,
) -> None:
    changes = after or {}
    if "memory_state" in changes:
        _restore_image(con, user_id, memory_id, before.get("memory_state"))
    if "dream_artifacts" in changes:
        _restore_artifact(con, user_id, memory_id, before.get("dream_artifacts"))
    if "dream_lineage" in changes:
        _restore_lineage(con, user_id, memory_id, before.get("dream_lineage") or [])
    if before.get("images_version") != 2:
        if run_id:
            for table in ("memory_encounters", "memory_edges"):
                con.execute(f"DELETE FROM {table} WHERE user_id=? AND run_id=?", (user_id, run_id))
        for question in after.get("open_questions") or []:
            con.execute("DELETE FROM dream_open_questions WHERE question_id=? AND user_id=?", (question.get("question_id"), user_id))
        for page in after.get("topic_pages") or []:
            con.execute("DELETE FROM dream_topic_pages WHERE slug=? AND user_id=?", (page.get("slug"), user_id))
        return

    before_encounters = {
        _encounter_identity(image, memory_id): image for image in before.get("memory_encounters") or []
    }
    for encounter in after.get("encounters") or []:
        mid, machine, session, source = _encounter_identity(encounter, memory_id)
        con.execute(
            "DELETE FROM memory_encounters WHERE user_id=? AND memory_id=? AND machine_id=? AND session_id=? AND encounter_source=?",
            (user_id, mid, machine, session, source),
        )
        image = before_encounters.get((mid, machine, session, source))
        if image is not None:
            _restore_rows(con, "memory_encounters", [image])
    before_edges = {
        (str(image.get("src_memory_id")), image.get("relation"), str(image.get("dst_memory_id"))): image
        for image in before.get("memory_edges") or []
    }
    for edge in after.get("edges") or []:
        src = str(edge.get("src_memory_id") or memory_id)
        key = (src, edge["relation"], str(edge["dst_memory_id"]))
        con.execute(
            "DELETE FROM memory_edges WHERE user_id=? AND src_memory_id=? AND relation=? AND dst_memory_id=?",
            (user_id, *key),
        )
        image = before_edges.get(key)
        if image is not None:
            _restore_rows(con, "memory_edges", [image])
    before_questions = {image["question_id"]: image for image in before.get("dream_open_questions") or []}
    for question in after.get("open_questions") or []:
        question_id = question["question_id"]
        con.execute("DELETE FROM dream_open_questions WHERE question_id=? AND user_id=?", (question_id, user_id))
        image = before_questions.get(question_id)
        if image is not None:
            _restore_rows(con, "dream_open_questions", [image])
    before_pages = {image["slug"]: image for image in before.get("dream_topic_pages") or []}
    for page in after.get("topic_pages") or []:
        slug = page["slug"]
        con.execute("DELETE FROM dream_topic_pages WHERE slug=? AND user_id=?", (slug, user_id))
        image = before_pages.get(slug)
        if image is not None:
            _restore_rows(con, "dream_topic_pages", [image])


def _state_values(
    image: dict | None,
    memory_id: str,
    payload: dict,
    *,
    target_hash: str | None = None,
    run_id: str | None = None,
) -> dict:
    current = dict(image or {})
    hash_value = payload.get("hash")
    if hash_value is None:
        hash_value = target_hash if target_hash is not None else current.get("last_dreamed_hash")
    dream_run_id = (
        run_id
        if run_id is not None
        else payload.get("last_dream_run_id") or current.get("last_dream_run_id")
    )
    current.update({
        "kind": "dream" if payload.get("origin") == "dream" else current.get("kind") or "atomic",
        "archived": int(bool(payload.get("archived", current.get("archived")))),
        "dream_state": payload.get("dream_state") or current.get("dream_state") or "active",
        "epistemic_status": payload.get("epistemic_status") or current.get("epistemic_status"),
        "confidence": payload.get("confidence", current.get("confidence")),
        "decay_factor": payload.get("decay_factor", current.get("decay_factor") or 1.0),
        "derivability": payload.get("derivability", current.get("derivability")),
        "first_seen_at": payload.get("first_seen_at", current.get("first_seen_at")),
        "last_seen_at": payload.get("last_seen_at", current.get("last_seen_at")),
        "encounter_count": payload.get("encounter_count", current.get("encounter_count") or 1),
        "superseded_by": payload.get("superseded_by", current.get("superseded_by")),
        "valid_until": payload.get("valid_until", current.get("valid_until")),
        "scope_qualifier": payload.get("scope_qualifier", current.get("scope_qualifier")),
        "conflict_group_id": payload.get("conflict_group_id", current.get("conflict_group_id")),
        "categories_json": json.dumps(payload["categories"]) if "categories" in payload else current.get("categories_json"),
        "last_dreamed_hash": hash_value,
        "last_dream_run_id": dream_run_id,
    })
    return {key: current.get(key) for key in ledger_columns.STATE_COLUMNS}


def _upsert_state(con: sqlite3.Connection, user_id: str, memory_id: str, values: dict) -> None:
    values = {key: values.get(key) for key in ledger_columns.STATE_COLUMNS}
    values["kind"] = values.get("kind") or "atomic"
    values["archived"] = int(bool(values.get("archived")))
    values["dream_state"] = values.get("dream_state") or "active"
    values["decay_factor"] = 1.0 if values.get("decay_factor") is None else values["decay_factor"]
    values["encounter_count"] = 1 if values.get("encounter_count") is None else values["encounter_count"]
    assignments = ",".join(f"{key}=excluded.{key}" for key in ledger_columns.STATE_COLUMNS)
    con.execute(
        f"INSERT INTO memory_state(user_id,memory_id,{','.join(ledger_columns.STATE_COLUMNS)},updated_at) "
        f"VALUES(?,?,{','.join('?' for _ in ledger_columns.STATE_COLUMNS)},?) "
        f"ON CONFLICT(user_id,memory_id) DO UPDATE SET {assignments},updated_at=excluded.updated_at",
        (user_id, memory_id, *(values[key] for key in ledger_columns.STATE_COLUMNS), now_iso()),
    )


def _restore_image(con: sqlite3.Connection, user_id: str, memory_id: str, image: dict | None) -> None:
    if image is None:
        con.execute("DELETE FROM memory_state WHERE user_id=? AND memory_id=?", (user_id, memory_id))
        return
    values = {key: image.get(key) for key in ledger_columns.STATE_COLUMNS}
    _upsert_state(con, user_id, memory_id, values)
    con.execute("UPDATE memory_state SET updated_at=? WHERE user_id=? AND memory_id=?", (image.get("updated_at") or now_iso(), user_id, memory_id))


def _restore_artifact(con: sqlite3.Connection, user_id: str, memory_id: str, image: dict | None) -> None:
    if image is None:
        con.execute("DELETE FROM dream_artifacts WHERE user_id=? AND memory_id=?", (user_id, memory_id))
        return
    columns = [key for key in image if key not in ("user_id", "memory_id")]
    assignments = ",".join(f"{key}=excluded.{key}" for key in columns)
    con.execute(
        f"INSERT INTO dream_artifacts(user_id,memory_id,{','.join(columns)}) VALUES(?,?,{','.join('?' for _ in columns)}) "
        f"ON CONFLICT(user_id,memory_id) DO UPDATE SET {assignments}",
        (user_id, memory_id, *(image[key] for key in columns)),
    )


def _restore_lineage(con: sqlite3.Connection, user_id: str, memory_id: str, images: list[dict]) -> None:
    con.execute("DELETE FROM dream_lineage WHERE user_id=? AND child_memory_id=?", (user_id, memory_id))
    for image in images:
        columns = [key for key in image if key not in ("user_id", "child_memory_id")]
        con.execute(
            f"INSERT INTO dream_lineage(user_id,child_memory_id,{','.join(columns)}) VALUES(?,?,{','.join('?' for _ in columns)})",
            (user_id, memory_id, *(image[key] for key in columns)),
        )


def recompute_encounters(con: sqlite3.Connection, user_id: str, memory_id: str, client) -> None:
    """Recompute lifecycle aggregates after removing a run's encounter rows."""
    from mem0_adapter.dream import encounters

    if memory_id == "orientation" or memory_id.startswith("wiki:"):
        return
    state = state_image(con, user_id, memory_id)
    if artifact_image(con, user_id, memory_id) is not None or (state or {}).get("kind") == "dream":
        return
    records = client.retrieve([memory_id], with_vector=False)
    point = records[0] if records else {"id": memory_id, "payload": state or {}}
    if not point.get("payload") and state:
        point["payload"] = state
    encounter_rows = rows(con.execute(
        "SELECT * FROM memory_encounters WHERE user_id=? AND memory_id=? ORDER BY seen_at",
        (user_id, memory_id),
    ))
    if state is None and not encounter_rows:
        return
    aggregate = encounters.atomic_aggregate(point, state=state, encounters=encounter_rows)
    values = dict(state or {})
    values.update(aggregate)
    _upsert_state(con, user_id, memory_id, values)
    fields = {key: value for key, value in aggregate.items() if value is not None}
    current = point.get("payload") or {}
    changed = {key: value for key, value in fields.items() if current.get(key) != value}
    if changed:
        client.set_payload(
            {**changed, "rev": int(current.get("rev") or 0) + 1}, [memory_id], wait=True,
        )


def _apply_ledger(con: sqlite3.Connection, user_id: str, operation: dict) -> None:
    changes = operation.get("ledger_after") or {}
    target = str(operation["target_memory_id"])
    if changes.get("memory_state") is not None:
        values = dict(changes["memory_state"])
        values.setdefault("kind", "dream" if (operation.get("insert_payload") or {}).get("origin") == "dream" else "atomic")
        current = state_image(con, user_id, target) or {}
        previous = (operation.get("ledger_before") or {}).get("memory_state") or {}
        changed_keys = set(operation.get("fields") or {})
        for key in ledger_columns.STATE_COLUMNS:
            if values.get(key) != previous.get(key):
                changed_keys.add(key)
        for key in ledger_columns.STATE_COLUMNS:
            if key not in changed_keys and key in current:
                values[key] = current[key]
        _upsert_state(con, user_id, target, values)
    for encounter in changes.get("encounters") or []:
        con.execute(
            "INSERT OR IGNORE INTO memory_encounters(user_id,memory_id,machine_id,session_id,seen_at,"
            "encounter_source,counted,new_memory_id,event_range_start,event_range_end,run_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, encounter.get("memory_id") or target, encounter.get("machine_id") or "dream",
             encounter.get("session_id") or "dream", encounter.get("seen_at") or now_iso(),
             encounter.get("source") or encounter.get("encounter_source") or "dream_merge",
             int(encounter.get("counted", True)), encounter.get("new_memory_id"),
             encounter.get("event_range_start"), encounter.get("event_range_end"),
             operation["run_id"], now_iso()),
        )
    for edge in changes.get("edges") or []:
        con.execute(
            "INSERT OR IGNORE INTO memory_edges(user_id,src_memory_id,relation,dst_memory_id,scope_qualifier,weight,run_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (user_id, edge.get("src_memory_id") or target, edge["relation"], edge["dst_memory_id"],
             edge.get("scope_qualifier"), float(edge.get("weight") or 1.0), operation["run_id"], now_iso()),
        )
    artifact = changes.get("dream_artifacts")
    if artifact is not None:
        values = dict(artifact)
        values["user_id"] = user_id
        values["memory_id"] = target
        columns = [key for key in values if key not in ("user_id", "memory_id")]
        assignments = ",".join(f"{key}=excluded.{key}" for key in columns)
        con.execute(
            f"INSERT INTO dream_artifacts(user_id,memory_id,{','.join(columns)}) VALUES(?,?,{','.join('?' for _ in columns)}) "
            f"ON CONFLICT(user_id,memory_id) DO UPDATE SET {assignments}",
            (user_id, target, *(values[key] for key in columns)),
        )
    if "dream_lineage" in changes:
        con.execute(
            "DELETE FROM dream_lineage WHERE user_id=? AND child_memory_id=?",
            (user_id, target),
        )
    for lineage in changes.get("dream_lineage") or []:
        values = dict(lineage)
        values["user_id"] = user_id
        values["child_memory_id"] = target
        columns = [key for key in values if key not in ("user_id", "child_memory_id")]
        con.execute(
            f"INSERT OR REPLACE INTO dream_lineage(user_id,child_memory_id,{','.join(columns)}) VALUES(?,?,{','.join('?' for _ in columns)})",
            (user_id, target, *(values[key] for key in columns)),
        )
    for page in changes.get("topic_pages") or []:
        text = str(page.get("content") or "")
        status = page.get("status") or "active"
        redirect = page.get("redirect_to_slug")
        con.execute(
            "INSERT INTO dream_topic_pages(user_id,slug,title,file_path,status,redirect_to_slug,line_count,byte_count,"
            "source_memory_ids_json,content_hash,last_dream_run_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id,slug) DO UPDATE SET title=excluded.title,file_path=excluded.file_path,status=excluded.status,"
            "redirect_to_slug=excluded.redirect_to_slug,line_count=excluded.line_count,byte_count=excluded.byte_count,"
            "source_memory_ids_json=excluded.source_memory_ids_json,content_hash=excluded.content_hash,"
            "last_dream_run_id=excluded.last_dream_run_id,updated_at=excluded.updated_at",
            (user_id, page["slug"], page.get("title") or page["slug"], page.get("path") or page.get("file_path"),
             status, redirect, len(text.splitlines()), len(text.encode("utf-8")),
             json.dumps(page.get("source_memory_ids") or []),
             hashlib.sha256(text.encode("utf-8")).hexdigest(), operation["run_id"], now_iso()),
        )
    for question in changes.get("open_questions") or []:
        con.execute(
            "INSERT OR REPLACE INTO dream_open_questions(question_id,user_id,project_id,question_text,source_memory_ids_json,status,run_id,created_at,resolved_by_memory_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (question["question_id"], user_id, question.get("project_id"), question["question_text"],
             json.dumps(question.get("source_memory_ids") or []), question.get("status") or "open",
             operation["run_id"], now_iso(), question.get("resolved_by_memory_id")),
        )


def _journal(con: sqlite3.Connection, operation: dict, seq: int) -> None:
    con.execute(
        "INSERT INTO dream_journal(user_id,run_id,seq,proposal_id,op_type,target_memory_id,expected_token_json,"
        "fields_json,insert_payload_json,ledger_before_json,ledger_after_json,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'PREPARED')",
        (operation["user_id"], operation["run_id"], seq, operation.get("proposal_id"), operation["op_type"],
         operation["target_memory_id"], json.dumps(operation.get("expected_token") or {}),
         json.dumps(operation.get("fields_json") or {}, default=str),
         json.dumps({"update_artifact_id": operation.get("update_artifact_id"), **(operation.get("insert_payload") or {})}, default=str),
         json.dumps(operation.get("ledger_before") or {}, default=str),
         json.dumps(operation.get("ledger_after") or {}, default=str)),
    )


def _mark(con: sqlite3.Connection, run_id: str, seq: int, status: str, token: dict | None = None) -> None:
    con.execute(
        "UPDATE dream_journal SET status=?,applied_at=?,applied_token_json=? WHERE run_id=? AND seq=? AND status='PREPARED'",
        (status, now_iso() if status == "APPLIED" else None, json.dumps(token or {}) if token is not None else None, run_id, seq),
    )


def _group_key(operation: dict) -> str:
    return str(operation.get("atomic_group") or operation.get("proposal_id") or operation["target_memory_id"])


def _proposal_key(operation: dict) -> str:
    return str(operation.get("proposal_id") or operation.get("target_memory_id") or "")


def _operation_keys(operation: dict) -> set[str]:
    groups = operation.get("_atomic_groups") or [operation.get("atomic_group") or _group_key(operation)]
    proposals = operation.get("_proposal_ids") or [operation.get("proposal_id")]
    keys = {f"group:{value}" for value in groups if value}
    keys.update(f"proposal:{value}" for value in proposals if value)
    if operation.get("op_type") in ("QDRANT_PATCH", "QDRANT_INSERT"):
        keys.add(f"target:{operation['target_memory_id']}")
    if not keys:
        keys.add(f"target:{operation['target_memory_id']}")
    return keys


def _components(operations: list[dict]) -> list[list[dict]]:
    """Keep every operation connected by a proposal or atomic group together."""
    parents = list(range(len(operations)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left, right = find(left), find(right)
        if left != right:
            parents[right] = left

    seen: dict[str, int] = {}
    for index, operation in enumerate(operations):
        for key in _operation_keys(operation):
            if key in seen:
                union(index, seen[key])
            else:
                seen[key] = index
    grouped: dict[int, list[dict]] = {}
    for index, operation in enumerate(operations):
        grouped.setdefault(find(index), []).append(operation)
    return list(grouped.values())


def _merge_ledger_value(key: str, left, right):
    if key in {"encounters", "edges", "open_questions", "topic_pages", "dream_lineage"}:
        values = [*(left or []), *(right or [])]
        unique = {}
        for value in values:
            unique.setdefault(json.dumps(value, sort_keys=True, default=str), value)
        return list(unique.values())
    if isinstance(left, dict) and isinstance(right, dict):
        merged = dict(left)
        for child_key, value in right.items():
            if child_key not in merged:
                merged[child_key] = value
            else:
                merged[child_key] = _merge_ledger_value(child_key, merged[child_key], value)
        return merged
    return left if left is not None else right


def _merge_ledger_changes(changes: list[dict]) -> dict:
    merged: dict = {}
    for change in changes:
        for key, value in change.items():
            merged[key] = _merge_ledger_value(key, merged.get(key), value) if key in merged else value
    return merged


def _coalesce_plan(operations: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return accepted original operations and proposal-level rejections.

    Full-write conflicts are resolved before patch field conflicts. Rejecting
    a whole atomic group prevents a later stage from partially applying a
    correction or consolidation.
    """
    groups: dict[str, list[dict]] = {}
    for operation in operations:
        groups.setdefault(_group_key(operation), []).append(operation)

    rejected_groups: set[str] = set()
    rejection_records: dict[str, dict] = {}

    def reject_group(group: str, source_operations: list[dict], *, reject_rule: int,
                     reject_reason: str, non_blocking: bool,
                     field_conflicts: list[str] | None = None) -> None:
        if group in rejected_groups:
            return
        rejected_groups.add(group)
        source_proposals = {_proposal_key(item) for item in source_operations}
        for item in groups[group]:
            proposal_id = _proposal_key(item)
            if not proposal_id or proposal_id in rejection_records:
                continue
            is_source = proposal_id in source_proposals
            rejection_records[proposal_id] = {
                **item,
                "field_conflicts": (field_conflicts or []) if is_source else [],
                "validation": {
                    "status": "REJECTED",
                    "reject_rule": reject_rule if is_source else 3,
                    "reject_reason": reject_reason if is_source else "atomic-group-rejected",
                },
                "non_blocking": non_blocking,
            }

    # A group with two full writes, or a full and partial write, for one target
    # is malformed and cannot be applied partially.
    for group, items in groups.items():
        writes_by_target: dict[str, list[dict]] = {}
        for item in items:
            if item.get("op_type") in ("QDRANT_INSERT", "QDRANT_PATCH"):
                writes_by_target.setdefault(str(item["target_memory_id"]), []).append(item)
        malformed_sources = [
            item
            for target_items in writes_by_target.values()
            if (
                sum(item.get("op_type") == "QDRANT_INSERT" for item in target_items) > 1
                or (
                    any(item.get("op_type") == "QDRANT_INSERT" for item in target_items)
                    and any(item.get("op_type") == "QDRANT_PATCH" for item in target_items)
                )
            )
            for item in target_items
        ]
        if malformed_sources:
            reject_group(
                group, malformed_sources, reject_rule=10,
                reject_reason="conflicting-target-write", non_blocking=True,
            )

    # Keep the deterministic winner for each target. Recompute after rejecting
    # a losing group so its sibling inserts cannot win another target.
    while True:
        active = [item for item in operations if _group_key(item) not in rejected_groups]
        inserts_by_target: dict[str, list[dict]] = {}
        for item in active:
            if item.get("op_type") == "QDRANT_INSERT":
                inserts_by_target.setdefault(str(item["target_memory_id"]), []).append(item)
        duplicate = None
        for target_items in inserts_by_target.values():
            if len({_group_key(item) for item in target_items}) > 1:
                duplicate = target_items
                break
        if duplicate is None:
            break
        ordered = sorted(duplicate, key=lambda item: (
            stage_priority(item.get("stage")),
            -float(item.get("confidence") or 0.0),
            str(item.get("proposal_id") or ""),
        ))
        loser = ordered[1]
        reject_group(
            _group_key(loser), [loser], reject_rule=10,
            reject_reason="duplicate-target-insert", non_blocking=True,
        )

    # A patch in another group wins over a full payload built from the Stage 1
    # snapshot. Recompute after each rejection because a rejected group also
    # removes its sibling operations.
    while True:
        active = [item for item in operations if _group_key(item) not in rejected_groups]
        writes_by_target: dict[str, list[dict]] = {}
        for item in active:
            if item.get("op_type") in ("QDRANT_INSERT", "QDRANT_PATCH"):
                writes_by_target.setdefault(str(item["target_memory_id"]), []).append(item)
        conflict_insert = None
        for target_items in writes_by_target.values():
            patches = [item for item in target_items if item.get("op_type") == "QDRANT_PATCH"]
            for insert in (item for item in target_items if item.get("op_type") == "QDRANT_INSERT"):
                if any(_group_key(patch) != _group_key(insert) for patch in patches):
                    conflict_insert = insert
                    break
            if conflict_insert is not None:
                break
        if conflict_insert is None:
            break
        reject_group(
            _group_key(conflict_insert), [conflict_insert], reject_rule=10,
            reject_reason="conflicting-target-write", non_blocking=True,
        )

    operations = [item for item in operations if _group_key(item) not in rejected_groups]
    patches = sorted(
        (item for item in operations if item.get("op_type") == "QDRANT_PATCH"),
        key=lambda item: stage_priority(item.get("stage")),
    )

    while True:
        accepted_patches: list[dict] = []
        conflict_found = False
        for operation in patches:
            group = _group_key(operation)
            if group in rejected_groups:
                continue
            target = str(operation["target_memory_id"])
            fields = operation.get("fields") or {}
            conflicts: list[str] = []
            for previous in accepted_patches:
                if str(previous["target_memory_id"]) != target or _group_key(previous) == group:
                    continue
                previous_fields = previous.get("fields") or {}
                conflicts.extend(
                    key for key, value in fields.items()
                    if key in previous_fields and previous_fields[key] != value and key not in conflicts
                )
            if not conflicts:
                accepted_patches.append(operation)
                continue

            reject_group(
                group, [operation], reject_rule=10, reject_reason="field-conflict",
                non_blocking=False, field_conflicts=conflicts,
            )
            conflict_found = True
            break
        if not conflict_found:
            break

    accepted = [item for item in operations if _group_key(item) not in rejected_groups]
    return accepted, list(rejection_records.values())


def _split_rejections(rejections: list[dict]) -> tuple[list[dict], list[dict]]:
    blocking = [item for item in rejections if not item.get("non_blocking", False)]
    deduplicated = [item for item in rejections if item.get("non_blocking", False)]
    return blocking, deduplicated


def coalesce(operations: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return one merged patch per target plus proposal-level rejections."""
    accepted, rejected = _coalesce_plan(operations)
    by_target: dict[str, list[dict]] = {}
    for operation in accepted:
        if operation.get("op_type") == "QDRANT_PATCH":
            by_target.setdefault(str(operation["target_memory_id"]), []).append(operation)
    merged = [item for item in accepted if item.get("op_type") != "QDRANT_PATCH"]
    merged.extend(_merged_patch(items) for items in by_target.values())
    return merged, rejected


def _physical_count(component: list[dict]) -> int:
    patch_targets = {
        str(item["target_memory_id"]) for item in component
        if item.get("op_type") == "QDRANT_PATCH"
    }
    return len(component) - sum(
        1 for item in component
        if item.get("op_type") == "QDRANT_PATCH"
    ) + len(patch_targets)


def _batches(operations: list[dict]) -> list[list[dict]]:
    components = _components(operations)
    sizes = [_physical_count(component) for component in components]
    if any(size > 10 for size in sizes):
        raise ValueError("a Dream atomic component cannot exceed ten operations per batch")
    ordered = sorted(zip(components, sizes), key=lambda item: (
        not any(operation["op_type"] == "QDRANT_INSERT" for operation in item[0]),
        str(item[0][0].get("proposal_id") or ""),
    ))
    batches: list[list[dict]] = []
    current: list[dict] = []
    current_size = 0
    for component, size in ordered:
        if current and current_size + size > 10:
            batches.append(current)
            current = []
            current_size = 0
        current.extend(component)
        current_size += size
    if current:
        batches.append(current)
    return batches


def _index_content(operation: dict) -> tuple[Path, str]:
    path_value = operation.get("path")
    content = operation.get("content")
    index = operation.get("index")
    if isinstance(index, dict):
        if "path" in index:
            path_value = index.get("path")
        if "content" in index:
            content = index.get("content")
        elif "index" in index:
            content = index.get("index")
        else:
            content = index
    if isinstance(content, dict) and "path" in content and "content" in content:
        path_value = content.get("path")
        content = content.get("content")
    if not path_value:
        raise ValueError("INDEX_WRITE requires a path")
    if isinstance(content, (dict, list)):
        content = json.dumps(content, ensure_ascii=False, indent=2)
    return Path(str(path_value)), str(content if content is not None else operation.get("text") or "")


def _prepare_one(cfg, led, original: dict, client, run_id: str) -> dict:
    operation = dict(original)
    operation["user_id"] = led.user_id
    operation["run_id"] = run_id
    target = str(operation["target_memory_id"])
    if operation["op_type"] == "INDEX_WRITE":
        path, after = _index_content(operation)
        before = path.read_text(encoding="utf-8") if path.exists() else ""
        operation["path"] = str(path)
        operation["fields_json"] = {"content": [before, after]}
        operation["insert_payload"] = {"path": str(path)}
        operation["ledger_before"] = operation.get("ledger_before") or ledger_images(
            led.con, led.user_id, target, operation.get("ledger_after") or {}
        )
        operation["ledger_after"] = operation.get("ledger_after") or {}
    elif operation["op_type"] == "LEDGER_ONLY":
        try:
            records = client.retrieve([target], with_vector=False)
        except Exception:
            records = []
        current = (records[0].get("payload") or {}) if records else {}
        operation["_target_hash"] = current.get("hash")
        operation["fields_json"] = {}
        operation["ledger_before"] = ledger_images(
            led.con, led.user_id, target, operation.get("ledger_after") or {}
        )
        changes = dict(operation.get("ledger_after") or {})
        fields = operation.get("fields") or {}
        state_payload = {
            **(operation["ledger_before"].get("memory_state") or {}),
            **(changes.get("memory_state") or {}),
            **fields,
        }
        if fields or changes.get("memory_state") is not None:
            changes["memory_state"] = _state_values(
                operation["ledger_before"].get("memory_state"),
                target,
                state_payload,
                target_hash=current.get("hash"),
                run_id=operation["run_id"],
            )
        if changes:
            operation["ledger_after"] = changes
    elif operation["op_type"] == "QDRANT_PATCH":
        records = client.retrieve([target], with_vector=False)
        current = (records[0].get("payload") or {}) if records else {}
        operation["_target_hash"] = current.get("hash")
        fields = operation.get("fields") or {}
        operation["fields_json"] = {key: [current.get(key), value] for key, value in fields.items()}
        operation["ledger_before"] = ledger_images(
            led.con, led.user_id, target, operation.get("ledger_after") or {}
        )
        changes = dict(operation.get("ledger_after") or {})
        state_payload = {
            **(operation["ledger_before"].get("memory_state") or {}),
            **(changes.get("memory_state") or {}),
            **fields,
        }
        if fields or changes.get("memory_state") is not None:
            changes["memory_state"] = _state_values(
                operation["ledger_before"].get("memory_state"),
                target,
                state_payload,
                target_hash=current.get("hash"),
                run_id=operation["run_id"],
            )
        if changes:
            operation["ledger_after"] = changes
    elif operation["op_type"] == "QDRANT_INSERT":
        records = client.retrieve([target], with_vector=False)
        current = (records[0].get("payload") or {}) if records else {}
        payload = dict(operation.get("insert_payload") or {})
        payload["rev"] = int(current.get("rev") or 0) + 1
        operation["insert_payload"] = payload
        operation["_target_hash"] = payload.get("hash")
        operation["_new_insert"] = not current
        operation["_applied_payload"] = payload
        changed = {
            key: value for key, value in payload.items()
            if key != "rev" and current.get(key) != value
        } if current else {}
        operation["fields_json"] = changed and {key: [current.get(key), value] for key, value in changed.items()} or {}
        operation["ledger_before"] = ledger_images(
            led.con, led.user_id, target, operation.get("ledger_after") or {}
        )
        changes = dict(operation.get("ledger_after") or {})
        if payload:
            changes["memory_state"] = _state_values(
                operation["ledger_before"].get("memory_state"),
                target,
                payload,
                target_hash=payload.get("hash"),
                run_id=operation["run_id"],
            )
        if changes:
            operation["ledger_after"] = changes
    return operation


def _prepare(cfg, led, operations: list[dict], client) -> list[dict]:
    run_id = str(operations[0]["run_id"])
    prepared: list[dict] = []
    for seq, original in enumerate(operations, 1):
        operation = _prepare_one(cfg, led, original, client, run_id)
        operation["_journal_seq"] = seq
        prepared.append(operation)
    return prepared


def _guard_group(client, group: list[dict], points: dict[str, dict] | None = None) -> tuple[bool, dict[str, dict]]:
    if points is None:
        ids: set[str] = set()
        for operation in group:
            target = str(operation["target_memory_id"])
            if operation["op_type"] not in ("INDEX_WRITE", "LEDGER_ONLY"):
                ids.add(target)
            ids.update(str(value) for value in operation.get("parents") or [])
            if not operation.get("cas_exempt"):
                ids.update(str(value) for value in operation.get("cited_memory_ids") or [])
        ids.discard("")
        records = client.retrieve(sorted(ids), with_vector=False) if ids else []
        points = {str(record["id"]): record.get("payload") or {} for record in records}
    for operation in group:
        target = str(operation["target_memory_id"])
        if operation["op_type"] == "INDEX_WRITE" and target == "orientation":
            # Orientation citations are filtered at publication, not CAS-aborted.
            continue
        if operation.get("cas_exempt") and operation["op_type"] == "INDEX_WRITE":
            continue
        is_new = operation["op_type"] == "QDRANT_INSERT" and target not in points
        if operation["op_type"] == "QDRANT_INSERT" and operation.get("update_artifact_id"):
            is_new = False
        if operation["op_type"] not in ("INDEX_WRITE", "LEDGER_ONLY") and not is_new:
            payload = points.get(target)
            if payload is None or payload.get("archived") is True:
                return False, points
            expected = operation.get("expected_token")
            if not isinstance(expected, dict) or not expected:
                return False, points
            if payload_ops.token(payload) != expected:
                return False, points
        cited = {
            str(value) for value in [
                *(operation.get("parents") or []),
                *([] if operation.get("cas_exempt") else operation.get("cited_memory_ids") or []),
            ] if value
        }
        for memory_id in cited:
            payload = points.get(memory_id)
            if payload is None or payload.get("archived") is True:
                return False, points
            expected = (operation.get("expected_tokens") or {}).get(memory_id)
            if not isinstance(expected, dict) or not expected:
                return False, points
            if payload_ops.token(payload) != expected:
                return False, points
    return True, points


def _merged_patch(operations: list[dict]) -> dict:
    """Combine valid patches for one target into a single physical write."""
    ordered = sorted(operations, key=lambda item: stage_priority(item.get("stage")))
    merged = dict(ordered[0])
    merged["fields"] = {}
    merged["fields_json"] = {}
    merged["_proposal_ids"] = []
    merged["_atomic_groups"] = []
    ledger_changes: list[dict] = []
    parents: list[str] = []
    expected_tokens: dict = {}
    for operation in ordered:
        for key, value in (operation.get("fields") or {}).items():
            merged["fields"].setdefault(key, value)
        merged["fields_json"].update(operation.get("fields_json") or {})
        proposal_id = _proposal_key(operation)
        if proposal_id and proposal_id not in merged["_proposal_ids"]:
            merged["_proposal_ids"].append(proposal_id)
        group = _group_key(operation)
        if group not in merged["_atomic_groups"]:
            merged["_atomic_groups"].append(group)
        if operation.get("ledger_after"):
            ledger_changes.append(operation["ledger_after"])
        for parent in operation.get("parents") or []:
            parent = str(parent)
            if parent not in parents:
                parents.append(parent)
        expected_tokens.update(operation.get("expected_tokens") or {})
        if operation.get("expected_token") and not merged.get("expected_token"):
            merged["expected_token"] = operation["expected_token"]
    if parents:
        merged["parents"] = parents
    if expected_tokens:
        merged["expected_tokens"] = expected_tokens
    if ledger_changes:
        merged["ledger_after"] = _merge_ledger_changes(ledger_changes)
    else:
        merged.pop("ledger_after", None)
    if merged["fields"] or any(operation.get("ledger_after") for operation in ordered):
        before_state = (ordered[0].get("ledger_before") or {}).get("memory_state")
        state = _state_values(
            before_state,
            str(merged["target_memory_id"]),
            merged["fields"],
            target_hash=ordered[0].get("_target_hash"),
            run_id=ordered[0].get("run_id"),
        )
        for operation in ordered:
            previous = (operation.get("ledger_before") or {}).get("memory_state") or {}
            current = (operation.get("ledger_after") or {}).get("memory_state") or {}
            for key in ledger_columns.STATE_COLUMNS:
                if key not in ("last_dreamed_hash", "last_dream_run_id") and key not in (operation.get("fields") or {}) and current.get(key) != previous.get(key):
                    state[key] = current.get(key)
        merged.setdefault("ledger_after", {})["memory_state"] = state
    return merged


def _apply_qdrant(client, operation: dict, points: dict[str, dict], memory_factory) -> dict:
    target = str(operation["target_memory_id"])
    if operation["op_type"] == "QDRANT_PATCH":
        fields = operation.get("fields") or {}
        revision = int((points.get(target) or {}).get("rev") or 0) + 1
        applied = {**fields, "rev": revision}
        client.set_payload(applied, [target], wait=True)
        operation["_applied_payload"] = applied
        operation["_applied_token"] = payload_ops.token({**(points.get(target) or {}), **applied})
        return applied
    if operation["op_type"] == "QDRANT_INSERT":
        payload = dict(operation.get("_applied_payload") or operation.get("insert_payload") or {})
        current = points.get(target) or {}
        payload["rev"] = int(payload.get("rev") or int(current.get("rev") or 0) + 1)
        operation["_applied_payload"] = payload
        operation["_applied_token"] = payload_ops.token({**current, **payload})
        mem = memory_factory() if callable(memory_factory) else memory_factory
        mem = mem or __import__("mem0_adapter.llm_provider", fromlist=["memory"]).memory(operation["cfg"])
        vector = operation.get("vector")
        if vector is None:
            vector = mem.embedding_model.embed(payload.get("data") or payload.get("text") or "", "add")
        mem.vector_store.insert(vectors=[vector], payloads=[payload], ids=[target])
        return payload
    return {}


def _index_citations(operation: dict) -> set[str]:
    """Return memory ids cited by an orientation index operation."""
    if str(operation.get("target_memory_id")) != "orientation":
        return set()
    try:
        _, content = _index_content(operation)
        index = json.loads(content)
    except (TypeError, ValueError, json.JSONDecodeError):
        return set()
    if not isinstance(index, dict):
        return set()
    cited: set[str] = set()
    for section in ("user_profile", "standing_constraints", "active_projects"):
        for item in index.get(section) or []:
            if not isinstance(item, dict):
                continue
            citations = item.get("citations") or []
            if isinstance(citations, str):
                citations = [citations]
            cited.update(str(value) for value in citations if value)
    cited.discard("")
    return cited


def _citation_payload_active(cfg, payload: dict | None, expected_token: dict | None = None) -> bool:
    if not payload:
        return False
    metadata = payload.get("metadata") or {}
    merged = {**payload, **metadata} if isinstance(metadata, dict) else payload
    if (
        merged.get("user_id") != cfg.user_id
        or merged.get("archived") is True
        or merged.get("origin") == "dream"
        or merged.get("classification") == "unmanaged"
        or merged.get("superseded_by")
        or merged.get("dream_state") in ("deleted", "tombstoned", "rolled_back")
    ):
        return False
    return expected_token is None or payload_ops.token(payload) == expected_token


def _filter_orientation_index(cfg, operation: dict, client) -> None:
    """Drop citations that are no longer active immediately before publication."""
    cited = _index_citations(operation)
    if not cited:
        return
    records = client.retrieve(sorted(cited), with_vector=False)
    current = {str(record["id"]): record.get("payload") or {} for record in records}
    _, content = _index_content(operation)
    try:
        index = json.loads(content)
    except (TypeError, ValueError, json.JSONDecodeError):
        return
    if not isinstance(index, dict):
        return

    expected_tokens = operation.get("expected_tokens") or {}

    def active(memory_id: str) -> bool:
        expected = expected_tokens.get(memory_id)
        if expected_tokens and expected is None:
            return False
        return _citation_payload_active(cfg, current.get(memory_id), expected)

    def citations(item: dict) -> list[str]:
        values = item.get("citations") or []
        if isinstance(values, str):
            values = [values]
        return [str(value) for value in values if value]

    def keep(item) -> bool:
        if not isinstance(item, dict):
            return False
        values = citations(item)
        return bool(values) and all(active(value) for value in values)

    for section in ("user_profile", "standing_constraints"):
        kept = []
        for item in index.get(section) or []:
            if keep(item):
                if isinstance(item.get("citations"), str):
                    item = {**item, "citations": citations(item)}
                kept.append(item)
        index[section] = kept
    projects = []
    for item in index.get("active_projects") or []:
        if not isinstance(item, dict):
            continue
        values = citations(item)
        if not all(active(value) for value in values):
            continue
        if isinstance(item.get("citations"), str):
            item = {**item, "citations": values}
        projects.append(item)
    index["active_projects"] = projects
    after = json.dumps(index, ensure_ascii=False, indent=2)
    operation["content"] = after
    operation.pop("index", None)
    operation["fields_json"] = {
        **(operation.get("fields_json") or {}),
        "content": [(operation.get("fields_json") or {}).get("content", ["", after])[0], after],
    }
    operation["cited_memory_ids"] = sorted({
        value
        for section in ("user_profile", "standing_constraints", "active_projects")
        for item in index.get(section) or []
        if isinstance(item, dict)
        for value in citations(item)
    })


def _sync_index_journal(con: sqlite3.Connection, operation: dict) -> None:
    """Persist the actual after-image when publication filtered citations."""
    seq = operation.get("_journal_seq")
    if seq is None or operation.get("op_type") != "INDEX_WRITE":
        return
    _, after = _index_content(operation)
    before = (operation.get("fields_json") or {}).get("content", ["", after])[0]
    con.execute(
        "UPDATE dream_journal SET fields_json=?,insert_payload_json=?,ledger_after_json=? "
        "WHERE run_id=? AND seq=?",
        (
            json.dumps({"content": [before, after]}, default=str),
            json.dumps({"update_artifact_id": operation.get("update_artifact_id"), **(operation.get("insert_payload") or {})}, default=str),
            json.dumps(operation.get("ledger_after") or {}, default=str),
            operation["run_id"], seq,
        ),
    )


def _apply_index(operation: dict) -> dict:
    path, after = _index_content(operation)
    target = str(operation.get("target_memory_id") or "")
    if target.startswith("wiki:"):
        from mem0_adapter.dream import wiki

        slug = target[5:]
        proposed = [{"slug": slug, "content": after}]
        if slug == "index":
            proposed.extend(
                {"slug": page.stem, "content": page.read_text(encoding="utf-8")}
                for page in path.parent.glob("*.md") if page.stem != "index"
            )
        else:
            proposed.extend(
                {"slug": page.stem, "content": page.read_text(encoding="utf-8")}
                for page in path.parent.glob("*.md") if page.stem not in ("index", slug)
            )
        link_check = wiki.validate_links(None, root=path.parent, pages=proposed)
        if link_check["status"] != "VALIDATED":
            raise ValueError(f"wiki page has broken links: {link_check['broken']}")
        if slug != "index" and not after.lstrip().startswith("MOVED TO"):
            for source_id in operation.get("source_memory_ids") or []:
                citation = wiki.citation_for(str(source_id))
                if citation not in after:
                    raise ValueError(f"wiki page {slug} is missing citation for {source_id}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(after, encoding="utf-8")
    temporary.replace(path)
    return {"content": after}


def _rollback_applied_operation(client, operation: dict) -> None:
    """Best-effort inverse for a write that failed before its journal commit."""
    from mem0_adapter.dream import rollback

    target = str(operation["target_memory_id"])
    op_type = operation["op_type"]
    if op_type == "INDEX_WRITE":
        path, after = _index_content(operation)
        before = (operation.get("fields_json") or {}).get("content", ["", after])[0]
        if path.is_file() and path.read_text(encoding="utf-8") == after:
            if before:
                temporary = path.with_name(path.name + ".tmp")
                temporary.write_text(before, encoding="utf-8")
                temporary.replace(path)
            else:
                path.unlink(missing_ok=True)
        return
    records = client.retrieve([target], with_vector=False)
    if not records:
        return
    current = records[0].get("payload") or {}
    is_new_insert = op_type == "QDRANT_INSERT" and not operation.get("expected_token")
    if is_new_insert and not (operation.get("fields_json") or {}):
        inserted = operation.get("insert_payload") or {}
        if inserted.get("hash") and current.get("hash") == inserted.get("hash"):
            client.set_payload({"archived": True, "dream_state": "rolled_back",
                                "rev": int(current.get("rev") or 0) + 1}, [target], wait=True)
        return
    changes = operation.get("fields_json") or {}
    result = rollback.invert_fields(current, changes)
    if result["fields"]:
        client.set_payload({**result["fields"], "rev": int(current.get("rev") or 0) + 1}, [target], wait=True)


def _readback(client, operation: dict, applied: dict) -> bool:
    target = str(operation["target_memory_id"])
    if operation["op_type"] == "LEDGER_ONLY":
        return True
    if operation["op_type"] == "INDEX_WRITE":
        path, after = _index_content(operation)
        return path.is_file() and path.read_text(encoding="utf-8") == after
    records = client.retrieve([target], with_vector=False)
    if not records:
        return False
    payload = records[0].get("payload") or {}
    if operation["op_type"] == "QDRANT_INSERT":
        expected = operation.get("insert_payload") or {}
        return all(payload.get(key) == value for key, value in expected.items() if key != "rev")
    return all(payload.get(key) == value for key, value in (operation.get("fields") or {}).items())


def _update_run_counters(con: sqlite3.Connection, run_id: str, user_id: str) -> None:
    created = con.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT proposal_id FROM dream_proposals WHERE run_id=? AND user_id=? "
        "UNION SELECT proposal_id FROM dream_journal WHERE run_id=? AND user_id=? AND proposal_id IS NOT NULL)",
        (run_id, user_id, run_id, user_id),
    ).fetchone()[0]
    applied = con.execute(
        "SELECT COUNT(DISTINCT proposal_id) FROM dream_journal "
        "WHERE run_id=? AND user_id=? AND status='APPLIED' AND proposal_id IS NOT NULL",
        (run_id, user_id),
    ).fetchone()[0]
    rejected = con.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT proposal_id FROM dream_proposals WHERE run_id=? AND user_id=? AND status='REJECTED' "
        "UNION SELECT proposal_id FROM dream_journal WHERE run_id=? AND user_id=? "
        "AND status IN ('ABORTED_CAS','SKIPPED') AND proposal_id IS NOT NULL)",
        (run_id, user_id, run_id, user_id),
    ).fetchone()[0]
    con.execute(
        "UPDATE dream_runs SET proposals_created=?,proposals_applied=?,proposals_rejected=? "
        "WHERE run_id=? AND user_id=?",
        (created, applied, rejected, run_id, user_id),
    )


def _commit_legacy(cfg, led, operations: list[dict], *, qdrant=None, run_started_at: str | None = None,
                   deferred_min_at: str | None = None, memory_factory=None) -> dict:
    if not operations:
        return {"status": "SKIPPED", "applied": 0, "aborted": 0, "mismatches": [], "conflicts": [], "deduplicated": []}
    run_id = str(operations[0]["run_id"])
    operations, rejections = _coalesce_plan(operations)
    conflicts, deduplicated = _split_rejections(rejections)
    conflict_ids = [item.get("proposal_id") for item in conflicts]
    dedup_ids = [item.get("proposal_id") for item in deduplicated]
    for operation in rejections:
        validation = operation.get("validation") or {}
        led.con.execute(
            "UPDATE dream_proposals SET status='REJECTED',reject_rule=?,reject_reason=? "
            "WHERE proposal_id=? AND user_id=?",
            (
                validation.get("reject_rule"), validation.get("reject_reason"),
                operation.get("proposal_id"), led.user_id,
            ),
        )
    if rejections:
        led.con.commit()
    if not operations:
        led.con.execute(
            "UPDATE dream_runs SET status='PARTIAL',completed_at=?,summary_json=? WHERE run_id=?",
            (now_iso(), json.dumps({"conflicts": conflict_ids, "deduplicated": dedup_ids}), run_id),
        )
        led.con.commit()
        return {
            "status": "PARTIAL", "applied": 0, "aborted": 0, "write_failures": [],
            "mismatches": [], "conflicts": conflict_ids, "deduplicated": dedup_ids,
        }
    client = qdrant or payload_ops._client(cfg)
    index_only = all(operation["op_type"] == "INDEX_WRITE" for operation in operations)
    snapshot_name = None if index_only else client.snapshot()
    if not index_only and not snapshot_name:
        raise RuntimeError("Qdrant snapshot failed")
    backup_dir = Path(cfg.shared_dir) / "dream" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"memory-ledger-{run_id}.db"
    destination = sqlite3.connect(str(backup_path))
    try:
        led.con.backup(destination)
    finally:
        destination.close()
    led.con.execute(
        "UPDATE dream_runs SET qdrant_snapshot_name=?,ledger_backup_path=? WHERE run_id=?",
        (snapshot_name if isinstance(snapshot_name, str) else None, str(backup_path), run_id),
    )
    prepared = _prepare(cfg, led, operations, client)
    led.con.execute("UPDATE dream_runs SET status='COMMITTING',heartbeat_at=? WHERE run_id=?", (now_iso(), run_id))
    for seq, operation in enumerate(prepared, 1):
        _journal(led.con, operation, seq)
    led.con.commit()
    applied_count = 0
    aborted_count = 0
    write_failures: list[str] = []
    mismatches: list[str] = []
    for batch in _batches(prepared):
        for attempt in range(3):
            try:
                with locks.qdrant_write_lock(cfg, 2.0):
                    ids: set[str] = set()
                    for operation in batch:
                        if operation["op_type"] not in ("INDEX_WRITE", "LEDGER_ONLY"):
                            ids.add(str(operation["target_memory_id"]))
                        ids.update(str(value) for value in operation.get("parents") or [])
                        if not operation.get("cas_exempt"):
                            ids.update(str(value) for value in operation.get("cited_memory_ids") or [])
                    ids.discard("")
                    records = client.retrieve(sorted(ids), with_vector=False) if ids else []
                    points = {str(record["id"]): record.get("payload") or {} for record in records}

                    groups: dict[str, list[dict]] = {}
                    for operation in batch:
                        groups.setdefault(_group_key(operation), []).append(operation)
                    valid_groups: list[list[dict]] = []
                    aborted_groups: list[list[dict]] = []
                    for group in groups.values():
                        valid, _ = _guard_group(client, group, points)
                        (valid_groups if valid else aborted_groups).append(group)

                    writes: list[dict] = []
                    patches: dict[str, list[dict]] = {}
                    for group in valid_groups:
                        for operation in group:
                            if operation["op_type"] == "QDRANT_PATCH":
                                patches.setdefault(str(operation["target_memory_id"]), []).append(operation)
                            else:
                                writes.append(operation)
                    writes.extend(_merged_patch(items) for items in patches.values())

                    applied_writes: list[dict] = []
                    write_error: Exception | None = None
                    try:
                        for operation in writes:
                            if operation["op_type"] == "INDEX_WRITE":
                                _filter_orientation_index(cfg, operation, client)
                                _apply_index(operation)
                            elif operation["op_type"] in ("QDRANT_PATCH", "QDRANT_INSERT"):
                                operation["cfg"] = cfg
                                _apply_qdrant(client, operation, points, memory_factory)
                            applied_writes.append(operation)
                    except Exception as exc:
                        write_error = exc
                        for operation in reversed([*applied_writes, operation]):
                            try:
                                _rollback_applied_operation(client, operation)
                            except Exception:
                                mismatches.append(str(operation["target_memory_id"]))

                    failed_groups: list[list[dict]] = []
                    if write_error is not None:
                        write_failures.append(_diagnostic(write_error))
                        failed_groups = valid_groups
                        aborted_groups.extend(valid_groups)
                        valid_groups = []

                    if led.con.in_transaction:
                        led.con.rollback()
                    led.con.execute("BEGIN")
                    try:
                        for operation in applied_writes:
                            if operation["op_type"] == "INDEX_WRITE":
                                _sync_index_journal(led.con, operation)
                        applied_by_target = {
                            str(operation["target_memory_id"]): operation for operation in applied_writes
                        }
                        applied_patches = {
                            str(operation["target_memory_id"]): operation for operation in applied_writes
                            if operation["op_type"] == "QDRANT_PATCH"
                        }
                        ledger_applied_targets: set[str] = set()
                        for group in valid_groups:
                            for operation in group:
                                target = str(operation["target_memory_id"])
                                physical = applied_by_target.get(target)
                                if operation["op_type"] == "QDRANT_PATCH" and target in applied_patches:
                                    physical = applied_patches[target]
                                    operation["_applied_payload"] = physical.get("_applied_payload")
                                    operation["_applied_token"] = physical.get("_applied_token")
                                    if target not in ledger_applied_targets:
                                        _apply_ledger(led.con, led.user_id, physical)
                                        ledger_applied_targets.add(target)
                                else:
                                    _apply_ledger(led.con, led.user_id, operation)
                                _mark(led.con, run_id, operation["_journal_seq"], "APPLIED",
                                      operation.get("_applied_token") or payload_ops.token(operation.get("_applied_payload") or operation.get("insert_payload") or {}))
                                led.con.execute(
                                    "UPDATE dream_proposals SET status='APPLIED' WHERE proposal_id=? AND user_id=?",
                                    (operation.get("proposal_id"), led.user_id),
                                )
                                applied_count += 1
                        for group in aborted_groups:
                            is_write_failure = any(group is failed for failed in failed_groups)
                            journal_status = "SKIPPED" if is_write_failure else "ABORTED_CAS"
                            for operation in group:
                                _mark(led.con, run_id, operation["_journal_seq"], journal_status)
                                if is_write_failure:
                                    led.con.execute(
                                        "UPDATE dream_proposals SET status='REJECTED',reject_reason=? "
                                        "WHERE proposal_id=? AND user_id=?",
                                        (f"write-failed: {_diagnostic(write_error)}", operation.get("proposal_id"), led.user_id),
                                    )
                                else:
                                    led.con.execute(
                                        "UPDATE dream_proposals SET status='ABORTED_CAS' WHERE proposal_id=? AND user_id=?",
                                        (operation.get("proposal_id"), led.user_id),
                                    )
                                    aborted_count += 1
                        led.con.commit()
                    except Exception:
                        led.con.rollback()
                        for operation in reversed(applied_writes):
                            try:
                                _rollback_applied_operation(client, operation)
                            except Exception:
                                mismatches.append(str(operation["target_memory_id"]))
                        raise
                break
            except locks.LockTimeout:
                if attempt == 2:
                    raise
        else:
            continue
    for operation in prepared:
        status = led.con.execute("SELECT status FROM dream_journal WHERE run_id=? AND seq=?", (run_id, operation["_journal_seq"])).fetchone()
        if status and status[0] == "APPLIED" and not _readback(client, operation, {}):
            mismatches.append(str(operation["target_memory_id"]))
    watermark = min(run_started_at or now_iso(), deferred_min_at) if deferred_min_at else (run_started_at or now_iso())
    for operation in prepared:
        proposal_ids = operation.get("_proposal_ids") or [operation.get("proposal_id")]
        row = led.con.execute(
            "SELECT status FROM dream_journal WHERE run_id=? AND seq=?",
            (run_id, operation["_journal_seq"]),
        ).fetchone()
        proposal_status = row[0] if row else "ABORTED_CAS"
        if proposal_status == "APPLIED":
            proposal_status = "APPLIED"
        elif proposal_status == "ABORTED_CAS":
            proposal_status = "ABORTED_CAS"
        elif proposal_status == "SKIPPED":
            proposal_status = "REJECTED"
        else:
            proposal_status = "REJECTED"
        for proposal_id in proposal_ids:
            if proposal_id:
                led.con.execute(
                    "UPDATE dream_proposals SET status=? WHERE proposal_id=? AND user_id=?",
                    (proposal_status, proposal_id, led.user_id),
                )
    status = "PARTIAL" if mismatches or aborted_count or write_failures or conflict_ids else "COMPLETED"
    if status == "COMPLETED":
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,last_run_id,watermark_at,last_completed_at,total_runs) VALUES(?,?,?,?,?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET last_run_id=excluded.last_run_id,watermark_at=excluded.watermark_at,"
            "last_completed_at=excluded.last_completed_at,total_runs=dream_checkpoints.total_runs+1",
            (led.user_id, DREAM_PIPELINE_VERSION, run_id, watermark, now_iso()),
        )
        led.con.execute("UPDATE dream_counters SET adds_since_last_run=0,updated_at=? WHERE user_id=?", (now_iso(), led.user_id))
    pruned = prune_recovery_artifacts(cfg, led, client) if status in ("COMPLETED", "PARTIAL") else []
    led.con.execute("UPDATE dream_runs SET status=?,completed_at=?,summary_json=? WHERE run_id=?",
                    (status, now_iso(), json.dumps({
                        "mismatches": mismatches, "aborted": aborted_count,
                        "write_failures": write_failures,
                        "conflicts": conflict_ids,
                        "deduplicated": dedup_ids,
                        "pruned_snapshots": pruned,
                    }), run_id))
    _update_run_counters(led.con, run_id, led.user_id)
    led.con.commit()
    return {
        "status": status, "applied": applied_count, "aborted": aborted_count,
        "write_failures": write_failures, "mismatches": mismatches,
        "conflicts": conflict_ids, "deduplicated": dedup_ids,
        "pruned_snapshots": pruned,
    }


def _proposal_operations(operations: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for operation in operations:
        grouped.setdefault(_proposal_key(operation), []).append(operation)
    return grouped


def _merged_operation(operations: list[dict]) -> dict:
    patches = [item for item in operations if item.get("op_type") == "QDRANT_PATCH"]
    others = [item for item in operations if item.get("op_type") != "QDRANT_PATCH"]
    if not patches:
        return dict(operations[0])
    merged = _merged_patch(patches)
    merged["_source_operations"] = operations
    merged["_other_operations"] = others
    return merged


def _apply_merged_ledger(con, user_id: str, operation: dict) -> None:
    _apply_ledger(con, user_id, operation)


def commit(cfg, led, operations: list[dict], *, qdrant=None, run_started_at: str | None = None,
           deferred_min_at: str | None = None, memory_factory=None) -> dict:
    if not operations:
        return {"status": "SKIPPED", "applied": 0, "aborted": 0, "mismatches": [], "conflicts": [], "deduplicated": []}
    run_id = str(operations[0]["run_id"])
    accepted, rejections = _coalesce_plan(operations)
    conflicts, deduplicated = _split_rejections(rejections)
    conflict_ids = [item.get("proposal_id") for item in conflicts]
    dedup_ids = [item.get("proposal_id") for item in deduplicated]
    for operation in rejections:
        validation = operation.get("validation") or {}
        led.con.execute(
            "UPDATE dream_proposals SET status='REJECTED',reject_rule=?,reject_reason=? WHERE proposal_id=? AND user_id=?",
            (validation.get("reject_rule"), validation.get("reject_reason"), operation.get("proposal_id"), led.user_id),
        )
    if rejections:
        led.con.commit()
    if not accepted:
        led.con.execute(
            "UPDATE dream_runs SET status='PARTIAL',completed_at=?,summary_json=? WHERE run_id=? AND user_id=?",
            (now_iso(), json.dumps({"conflicts": conflict_ids, "deduplicated": dedup_ids}), run_id, led.user_id),
        )
        led.con.commit()
        return {
            "status": "PARTIAL", "applied": 0, "aborted": 0, "write_failures": [],
            "mismatches": [], "conflicts": conflict_ids, "deduplicated": dedup_ids,
        }

    client = qdrant or payload_ops._client(cfg)
    index_only = all(item.get("op_type") == "INDEX_WRITE" for item in accepted)
    snapshot_name = None if index_only else client.snapshot()
    if not index_only and not snapshot_name:
        raise RuntimeError("Qdrant snapshot failed")
    backup_dir = Path(cfg.shared_dir) / "dream" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"memory-ledger-{run_id}.db"
    destination = sqlite3.connect(str(backup_path))
    try:
        led.con.backup(destination)
    finally:
        destination.close()
    led.con.execute(
        "UPDATE dream_runs SET qdrant_snapshot_name=?,ledger_backup_path=? WHERE run_id=? AND user_id=?",
        (snapshot_name if isinstance(snapshot_name, str) else None, str(backup_path), run_id, led.user_id),
    )

    prepared = _prepare(cfg, led, accepted, client)
    led.con.execute("UPDATE dream_runs SET status='COMMITTING',heartbeat_at=? WHERE run_id=? AND user_id=?", (now_iso(), run_id, led.user_id))
    for seq, operation in enumerate(prepared, 1):
        _journal(led.con, operation, seq)
    led.con.commit()

    applied_count = 0
    aborted_count = 0
    write_failures: list[str] = []
    mismatches: list[str] = []
    for batch in _batches(prepared):
        for attempt in range(3):
            try:
                with locks.qdrant_write_lock(cfg, 2.0):
                    ids = {
                        str(value)
                        for operation in batch
                        for value in [
                            operation["target_memory_id"],
                            *(operation.get("parents") or []),
                            *([] if operation.get("cas_exempt") else operation.get("cited_memory_ids") or []),
                        ]
                        if operation.get("op_type") not in ("INDEX_WRITE", "LEDGER_ONLY")
                        or value != operation["target_memory_id"]
                    }
                    ids.discard("")
                    records = client.retrieve(sorted(ids), with_vector=False) if ids else []
                    points = {str(record["id"]): record.get("payload") or {} for record in records}
                    groups: dict[str, list[dict]] = {}
                    for operation in batch:
                        groups.setdefault(_group_key(operation), []).append(operation)
                    valid_groups: list[list[dict]] = []
                    aborted_groups: list[list[dict]] = []
                    for group in groups.values():
                        valid, _ = _guard_group(client, group, points)
                        (valid_groups if valid else aborted_groups).append(group)

                    writes: list[dict] = []
                    patches: dict[str, list[dict]] = {}
                    for group in valid_groups:
                        for operation in group:
                            if operation.get("op_type") == "QDRANT_PATCH":
                                patches.setdefault(str(operation["target_memory_id"]), []).append(operation)
                            else:
                                writes.append(operation)
                    writes.extend(_merged_patch(items) for items in patches.values())

                    applied_writes: list[dict] = []
                    write_error: Exception | None = None
                    try:
                        for operation in writes:
                            if operation.get("op_type") == "INDEX_WRITE":
                                _filter_orientation_index(cfg, operation, client)
                                _apply_index(operation)
                            elif operation.get("op_type") in ("QDRANT_PATCH", "QDRANT_INSERT"):
                                operation["cfg"] = cfg
                                _apply_qdrant(client, operation, points, memory_factory)
                            applied_writes.append(operation)
                    except Exception as exc:
                        write_error = exc
                        for operation in reversed([*applied_writes, operation]):
                            try:
                                _rollback_applied_operation(client, operation)
                            except Exception:
                                mismatches.append(str(operation["target_memory_id"]))

                    failed_groups = valid_groups if write_error is not None else []
                    if write_error is not None:
                        write_failures.append(_diagnostic(write_error))
                        aborted_groups.extend(valid_groups)
                        valid_groups = []

                    if led.con.in_transaction:
                        led.con.rollback()
                    led.con.execute("BEGIN")
                    try:
                        for operation in applied_writes:
                            if operation.get("op_type") == "INDEX_WRITE":
                                _sync_index_journal(led.con, operation)
                        applied_by_target = {str(item["target_memory_id"]): item for item in applied_writes}
                        applied_patches = {
                            str(item["target_memory_id"]): item for item in applied_writes
                            if item.get("op_type") == "QDRANT_PATCH"
                        }
                        ledger_applied_targets: set[str] = set()
                        for group in valid_groups:
                            for operation in group:
                                target = str(operation["target_memory_id"])
                                physical = applied_by_target.get(target)
                                if operation.get("op_type") == "QDRANT_PATCH" and target in applied_patches:
                                    physical = applied_patches[target]
                                    operation["_applied_payload"] = physical.get("_applied_payload")
                                    operation["_applied_token"] = physical.get("_applied_token")
                                    if target not in ledger_applied_targets:
                                        _apply_merged_ledger(led.con, led.user_id, physical)
                                        ledger_applied_targets.add(target)
                                else:
                                    _apply_ledger(led.con, led.user_id, operation)
                                _mark(led.con, run_id, operation["_journal_seq"], "APPLIED", operation.get("_applied_token"))
                                led.con.execute(
                                    "UPDATE dream_proposals SET status='APPLIED' WHERE proposal_id=? AND user_id=?",
                                    (operation.get("proposal_id"), led.user_id),
                                )
                                applied_count += 1
                        for group in aborted_groups:
                            is_write_failure = any(group is failed for failed in failed_groups)
                            for operation in group:
                                _mark(led.con, run_id, operation["_journal_seq"], "SKIPPED" if is_write_failure else "ABORTED_CAS")
                                if is_write_failure:
                                    led.con.execute(
                                        "UPDATE dream_proposals SET status='REJECTED',reject_reason=? WHERE proposal_id=? AND user_id=?",
                                        (f"write-failed: {_diagnostic(write_error)}", operation.get("proposal_id"), led.user_id),
                                    )
                                else:
                                    led.con.execute(
                                        "UPDATE dream_proposals SET status='ABORTED_CAS' WHERE proposal_id=? AND user_id=?",
                                        (operation.get("proposal_id"), led.user_id),
                                    )
                                    aborted_count += 1
                        led.con.commit()
                    except Exception:
                        led.con.rollback()
                        for operation in reversed(applied_writes):
                            try:
                                _rollback_applied_operation(client, operation)
                            except Exception:
                                mismatches.append(str(operation["target_memory_id"]))
                        raise
                break
            except locks.LockTimeout:
                if attempt == 2:
                    raise

    for operation in prepared:
        row = led.con.execute("SELECT status FROM dream_journal WHERE run_id=? AND seq=?", (run_id, operation["_journal_seq"])).fetchone()
        if row and row[0] == "APPLIED" and not _readback(client, operation, {}):
            mismatches.append(str(operation["target_memory_id"]))
    watermark = min(run_started_at or now_iso(), deferred_min_at) if deferred_min_at else (run_started_at or now_iso())
    status = "PARTIAL" if mismatches or aborted_count or write_failures or conflict_ids else "COMPLETED"
    if status == "COMPLETED":
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,last_run_id,watermark_at,last_completed_at,total_runs) VALUES(?,?,?,?,?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET last_run_id=excluded.last_run_id,watermark_at=excluded.watermark_at,last_completed_at=excluded.last_completed_at,total_runs=dream_checkpoints.total_runs+1",
            (led.user_id, DREAM_PIPELINE_VERSION, run_id, watermark, now_iso()),
        )
        led.con.execute("UPDATE dream_counters SET adds_since_last_run=0,updated_at=? WHERE user_id=?", (now_iso(), led.user_id))
    pruned = prune_recovery_artifacts(cfg, led, client) if status in ("COMPLETED", "PARTIAL") else []
    led.con.execute(
        "UPDATE dream_runs SET status=?,completed_at=?,summary_json=? WHERE run_id=? AND user_id=?",
        (status, now_iso(), json.dumps({"mismatches": mismatches, "aborted": aborted_count, "write_failures": write_failures, "conflicts": conflict_ids, "deduplicated": dedup_ids, "pruned_snapshots": pruned}), run_id, led.user_id),
    )
    _update_run_counters(led.con, run_id, led.user_id)
    led.con.commit()
    applied_proposal_ids = [
        row[0] for row in led.con.execute(
            "SELECT DISTINCT proposal_id FROM dream_journal WHERE run_id=? AND user_id=? AND status='APPLIED' AND proposal_id IS NOT NULL",
            (run_id, led.user_id),
        ).fetchall()
    ]
    return {"status": status, "applied": applied_count, "aborted": aborted_count, "write_failures": write_failures, "mismatches": mismatches, "conflicts": conflict_ids, "deduplicated": dedup_ids, "applied_proposal_ids": applied_proposal_ids, "pruned_snapshots": pruned}


__all__ = ["commit", "ledger_images", "rows", "now_iso"]
