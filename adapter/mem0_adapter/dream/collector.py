"""Stage 1 collection: read-only snapshots, seeds, queues and clustering.

No function in this module writes to provenance, evidence, Qdrant or the ledger.
The collector is intentionally dependency-injectable so tests never need a live
Qdrant server or a real harness data directory.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from mem0_adapter import federation, payload_ops


@dataclass
class Snapshot:
    points: dict[str, dict] = field(default_factory=dict)
    vectors: dict[str, Any] = field(default_factory=dict)
    vector_matrix: Any = field(default=None, repr=False)
    encounters_by_memory: dict[str, list[dict]] = field(default_factory=dict)
    provenance: dict[str, dict] = field(default_factory=dict)
    states: dict[str, dict] = field(default_factory=dict)
    artifacts: dict[str, dict] = field(default_factory=dict)
    lineage: list[dict] = field(default_factory=list)
    encounters: list[dict] = field(default_factory=list)
    access_counts: dict[str, int] = field(default_factory=dict)
    sessions: list[dict] = field(default_factory=list)
    clusters: list[list[str]] = field(default_factory=list)
    verification_queue: list[str] = field(default_factory=list)
    refresh_queue: list[str] = field(default_factory=list)
    recall_queue: list[dict] = field(default_factory=list)
    deferred_min_at: str | None = None
    watermark_at: str | None = None
    scanned_count: int = 0
    unmanaged_count: int = 0
    in_flight_ids: set[str] = field(default_factory=set)
    provenance_conflicts: set[str] = field(default_factory=set)
    tokens: dict[str, dict] = field(default_factory=dict)
    cluster_cache: dict[str, str] = field(default_factory=dict)
    cluster_keys: dict[tuple[str, ...], str] = field(default_factory=dict)
    clean_clusters: list[list[str]] = field(default_factory=list)
    deferred_clusters: list[list[str]] = field(default_factory=list)
    evaluated_clusters: list[list[str]] = field(default_factory=list)

    @property
    def active_managed_count(self) -> int:
        return sum(
            1 for point in self.points.values()
            if self.classification(point) in ("atomic", "dream")
            and not (point.get("payload") or point).get("archived")
            and str(point.get("id")) not in self.in_flight_ids
        )

    @staticmethod
    def classification(point: dict) -> str:
        if point.get("classification"):
            return str(point["classification"])
        payload = point.get("payload") or point
        if payload.get("origin") == "dream":
            return "dream"
        return "atomic" if payload.get("managed") is not False else "unmanaged"

    def as_dict(self) -> dict:
        points = {
            memory_id: {
                key: value for key, value in {
                    **point, "provenance": self.provenance.get(memory_id) or {}
                }.items() if key != "vector"
            }
            for memory_id, point in self.points.items()
        }
        return {
            "points": points,
            "tokens": self.tokens,
            "active_managed_count": self.active_managed_count,
            "clusters": self.clusters,
            "verification_queue": self.verification_queue,
            "refresh_queue": self.refresh_queue,
            "recall_queue": self.recall_queue,
            "encounters": self.encounters,
            "states": self.states,
            "artifacts": self.artifacts,
            "lineage": self.lineage,
            "provenance_conflicts": sorted(self.provenance_conflicts),
            "cluster_cache": self.cluster_cache,
            "clean_clusters": self.clean_clusters,
            "deferred_clusters": self.deferred_clusters,
            "evaluated_clusters": self.evaluated_clusters,
            "deferred_min_at": self.deferred_min_at,
            "watermark_at": self.watermark_at,
        }


def deferred_watermark(*, run_started_at: str, deferred_min_at: str | None) -> str:
    if not deferred_min_at:
        return run_started_at
    return min(run_started_at, deferred_min_at)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _rows(cursor) -> list[dict]:
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _read_only(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        return None


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def _registry_rows(cfg, registries: Iterable | None = None) -> tuple[list[dict], list[dict]]:
    """Read federated provenance without creating writable registry connections."""
    owned_connections: list[sqlite3.Connection] = []
    if registries is None:
        data_dirs = [Path(cfg.data_dir), *federation.discover_sibling_data_dirs(Path(cfg.data_dir))]
        registries = []
        for data_dir in data_dirs:
            path = data_dir / "provenance.db"
            if path.is_file():
                con = _read_only(path)
                if con is not None:
                    owned_connections.append(con)
                    registries.append(type("ReadOnlyRegistry", (), {"path": path, "con": con})())
    memories: list[dict] = []
    sessions: list[dict] = []
    try:
        for registry in registries:
            con = getattr(registry, "con", None)
            if con is None:
                continue
            try:
                memory_columns = _table_columns(con, "memories")
                session_columns = _table_columns(con, "sessions")
                optional = {"capture_cursor_start", "capture_cursor_end", "capture_span_sha256"}
                selected = [
                    "m.memory_id", "m.machine_id", "m.session_id", "m.event_range_start",
                    "m.event_range_end", "m.text_hash", "m.tags_json", "m.sync_state",
                    "m.created_at", "m.updated_at",
                ]
                selected.extend(f"m.{name}" for name in sorted(optional & memory_columns))
                session_selected = [
                    "s.host", "s.origin", "s.parser", "s.parser_version", "s.workspace_path",
                    "s.project_id", "s.session_start", "s.archive_path", "s.title",
                    "s.updated_at AS session_updated_at",
                ]
                session_selected = [
                    value for value in session_selected
                    if value.split(".")[1].split()[0] in session_columns
                ]
                sql = (
                    "SELECT " + ", ".join(selected + session_selected) +
                    " FROM memories m JOIN sessions s "
                    "ON s.machine_id=m.machine_id AND s.session_id=m.session_id "
                    "LEFT JOIN tombstones t ON t.memory_id=m.memory_id "
                    "WHERE m.sync_state != 'tombstoned' AND t.memory_id IS NULL"
                )
                registry_memories: list[dict] = []
                for row in _rows(con.execute(sql)):
                    row["data_dir"] = str(Path(registry.path).parent)
                    try:
                        row["tags"] = json.loads(row.get("tags_json") or "[]")
                    except (TypeError, ValueError):
                        row["tags"] = []
                    memories.append(row)
                    registry_memories.append(row)
                session_rows = _rows(con.execute("SELECT * FROM sessions"))
                for session in session_rows:
                    session["data_dir"] = str(Path(registry.path).parent)
                    session["memory_ids"] = [
                        str(row["memory_id"]) for row in registry_memories
                        if row.get("machine_id") == session.get("machine_id")
                        and row.get("session_id") == session.get("session_id")
                    ]
                sessions.extend(session_rows)
            except sqlite3.Error:
                continue
    finally:
        for con in owned_connections:
            con.close()
    return memories, sessions


def _ledger_rows(led) -> tuple[list[dict], list[dict], list[dict], list[dict], str | None]:
    if led is None:
        return [], [], [], [], None
    con = led.con
    states = _rows(con.execute("SELECT * FROM memory_state WHERE user_id=?", (led.user_id,)))
    artifacts = _rows(con.execute("SELECT * FROM dream_artifacts WHERE user_id=?", (led.user_id,)))
    lineage = _rows(con.execute("SELECT * FROM dream_lineage WHERE user_id=?", (led.user_id,)))
    encounters = _rows(con.execute(
        "SELECT * FROM memory_encounters WHERE user_id=? ORDER BY seen_at DESC LIMIT 1000",
        (led.user_id,),
    ))
    row = con.execute(
        "SELECT watermark_at FROM dream_checkpoints WHERE user_id=?", (led.user_id,)
    ).fetchone()
    return states, artifacts, lineage, encounters, (row[0] if row else None)


def _evidence_rows(cfg, watermark_at: str | None) -> tuple[list[dict], dict[tuple[str, str], str]]:
    retrievals: list[dict] = []
    latest_events: dict[tuple[str, str], str] = {}
    data_dirs = [Path(cfg.data_dir), *federation.discover_sibling_data_dirs(Path(cfg.data_dir))]
    for data_dir in data_dirs:
        con = _read_only(data_dir / "evidence.sqlite3")
        if con is None:
            continue
        try:
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "retrievals" in tables:
                sql = "SELECT session_id, repo_id, memory_id, injected_at FROM retrievals"
                args: tuple = ()
                if watermark_at:
                    # The checkpoint is the earliest deferred seed, not a
                    # half-open cursor.  Include that seed again next run.
                    sql += " WHERE injected_at >= ?"
                    args = (watermark_at,)
                for row in _rows(con.execute(sql, args)):
                    row["data_dir"] = str(data_dir)
                    retrievals.append(row)
            if "events" in tables:
                for row in _rows(con.execute(
                    "SELECT session_id, MAX(created_at) AS latest FROM events "
                    "WHERE session_id IS NOT NULL GROUP BY session_id"
                )):
                    key = (str(data_dir), str(row["session_id"]))
                    previous = latest_events.get(key)
                    if not previous or row["latest"] > previous:
                        latest_events[key] = row["latest"]
        except sqlite3.Error:
            continue
        finally:
            con.close()
    return retrievals, latest_events


def _access_counts(cfg, since: datetime) -> dict[str, int]:
    """Count recent retrieval signals without writing to evidence stores."""
    counts: dict[str, int] = {}
    data_dirs = [Path(cfg.data_dir), *federation.discover_sibling_data_dirs(Path(cfg.data_dir))]
    for data_dir in data_dirs:
        con = _read_only(data_dir / "evidence.sqlite3")
        if con is None:
            continue
        try:
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "retrievals" not in tables:
                continue
            for row in _rows(con.execute(
                "SELECT memory_id, injected_at FROM retrievals WHERE memory_id IS NOT NULL"
            )):
                injected = _parse_time(row.get("injected_at"))
                memory_id = str(row.get("memory_id") or "")
                if memory_id and not memory_id.startswith("orientation:") and injected and injected >= since:
                    counts[memory_id] = counts.get(memory_id, 0) + 1
        except sqlite3.Error:
            continue
        finally:
            con.close()
    return counts


def _qdrant_points(cfg, qdrant=None, *, with_vector: bool = True) -> list[dict]:
    client = qdrant or payload_ops._client(cfg)
    flt = {"must": [{"key": "user_id", "match": {"value": cfg.user_id}}]}
    from mem0_adapter.qdrant_rest import scroll_filtered_records

    records = scroll_filtered_records(
        client, flt, with_vector=with_vector, limit=250,
    )
    # Keep the ownership check as a second line of defense for client doubles and
    # older Qdrant implementations that do not apply filters correctly.
    return [
        record for record in records
        if (record.get("payload") or {}).get("user_id") == cfg.user_id
    ]


def _vector(point: dict) -> list[float] | None:
    value = point.get("vector")
    if isinstance(value, dict):
        value = value.get("") or next(iter(value.values()), None)
    if not isinstance(value, (list, tuple)):
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def _cosine(left, right) -> float:
    if left is None or right is None or len(left) == 0 or len(right) == 0 or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return float(dot / (left_norm * right_norm))


class Stage1TimeoutError(RuntimeError):
    pass


def _edges(vectors, order, threshold, *, on_numpy_missing=None, on_timeout=None, matrix=None):
    order = list(order)
    try:
        import numpy as np
    except ImportError:
        if on_numpy_missing is not None:
            on_numpy_missing()
        pairs_since_check = 0
        for i, left in enumerate(order):
            if on_timeout is not None:
                on_timeout()
            for j in range(i + 1, len(order)):
                pairs_since_check += 1
                if on_timeout is not None and pairs_since_check % 256 == 0:
                    on_timeout()
                if _cosine(vectors[left], vectors[order[j]]) >= threshold:
                    yield i, j
        return

    if not order:
        return
    if matrix is None:
        dimension = len(vectors[order[0]])
        matrix = np.zeros((len(order), dimension), dtype=np.float32)
        valid = np.zeros(len(order), dtype=bool)
        for index, memory_id in enumerate(order):
            value = vectors[memory_id]
            try:
                row = np.asarray(value, dtype=np.float32)
            except (TypeError, ValueError):
                continue
            if row.ndim != 1 or len(row) != dimension or not np.isfinite(row).all():
                continue
            norm = np.linalg.norm(row)
            if norm > 0:
                matrix[index] = row / norm
                valid[index] = True
    else:
        valid = np.linalg.norm(matrix, axis=1) > 0
    for start in range(0, len(order), 1024):
        if on_timeout is not None:
            on_timeout()
        stop = min(start + 1024, len(order))
        block = matrix[start:stop]
        remaining = matrix[start:]
        sims = block @ remaining.T
        valid_block = valid[start:stop, None]
        valid_remaining = valid[start:][None, :]
        sims = np.where(valid_block & valid_remaining, sims, 0.0)
        rows, columns = np.nonzero(sims >= threshold - 1e-4)
        for row, column in zip(rows, columns):
            i, j = start + int(row), start + int(column)
            if j <= i:
                continue
            similarity = float(sims[row, column])
            if abs(similarity - threshold) <= 1e-4 and _cosine(
                vectors[order[i]], vectors[order[j]]
            ) < threshold:
                continue
            yield i, j


def cluster_key(cfg, *, pipeline_version: str, prompt_version: str,
                fast_model: str, smart_model: str, members: list[dict]) -> str:
    """SHA-256 cache key required by DRM-8.15."""
    dream = getattr(cfg, "dream", {}) or {}
    material = {
        "pipeline_version": pipeline_version,
        "prompt_version": prompt_version,
        "fast_model": fast_model,
        "smart_model": smart_model,
        "instructions_sha256": hashlib.sha256(str(dream.get("instructions") or "").encode("utf-8")).hexdigest(),
        "tight_cosine_threshold": dream.get("tight_cosine_threshold"),
        "theme_cosine_threshold": dream.get("theme_cosine_threshold"),
        "members": sorted(
            f"{member.get('memory_id')}:{member.get('hash')}:"
            f"{member.get('dream_state')}:{member.get('encounter_count')}"
            for member in members
        ),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _cluster(snapshot: Snapshot, cfg, *, limit_clusters: int | None = None, started_at=None) -> list[list[str]]:
    dream = getattr(cfg, "dream", {}) or {}
    tight = float(dream.get("tight_cosine_threshold", 0.88))
    theme = float(dream.get("theme_cosine_threshold", 0.80))
    max_clusters = int(dream.get("max_clusters_per_run", 25))
    started_at = time.monotonic() if started_at is None else started_at

    def check_timeout() -> None:
        if time.monotonic() - started_at > float(dream.get("max_wall_seconds", 600)):
            raise Stage1TimeoutError()

    numpy_missing_logged = False

    def numpy_missing() -> None:
        nonlocal numpy_missing_logged
        if numpy_missing_logged:
            return
        numpy_missing_logged = True
        from mem0_adapter.dream import runctl

        runctl._write_log(cfg, "dream_numpy_missing")

    encounters_by_memory = getattr(snapshot, "encounters_by_memory", None)
    if encounters_by_memory is None:
        encounters_by_memory = {}
        for row in snapshot.encounters:
            encounters_by_memory.setdefault(str(row.get("memory_id") or ""), []).append(row)
        snapshot.encounters_by_memory = encounters_by_memory
    if limit_clusters is not None:
        if isinstance(limit_clusters, bool) or not isinstance(limit_clusters, int) or limit_clusters < 1:
            raise ValueError("limit_clusters must be a positive integer")
        max_clusters = min(max_clusters, limit_clusters)
    eligible = [
        memory_id for memory_id, point in snapshot.points.items()
        if snapshot.classification(point) in ("atomic", "dream")
        and not (point.get("payload") or point).get("archived")
        and memory_id not in snapshot.in_flight_ids
        and snapshot.vectors.get(memory_id)
    ]
    if not eligible:
        return []
    parent = {memory_id: memory_id for memory_id in eligible}

    def find(value: str) -> str:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    matrix = getattr(snapshot, "vector_matrix", None)
    for i, j in _edges(
        snapshot.vectors, eligible, tight,
        on_numpy_missing=numpy_missing, on_timeout=check_timeout, matrix=matrix,
    ):
        union(eligible[i], eligible[j])
    groups: dict[str, list[str]] = {}
    for memory_id in eligible:
        groups.setdefault(find(memory_id), []).append(memory_id)
    clusters = [sorted(group) for group in groups.values() if len(group) >= 2]
    for i, j in _edges(
        snapshot.vectors, eligible, min(theme - 0.05, tight),
        on_numpy_missing=numpy_missing, on_timeout=check_timeout, matrix=matrix,
    ):
        left, right = eligible[i], eligible[j]
        if find(left) == find(right):
            continue
        left_payload = snapshot.points[left].get("payload") or snapshot.points[left]
        right_payload = snapshot.points[right].get("payload") or snapshot.points[right]
        same_project = (
            left_payload.get("project_id") and left_payload.get("project_id") == right_payload.get("project_id")
            and left_payload.get("categories") == right_payload.get("categories")
        )
        if _cosine(snapshot.vectors[left], snapshot.vectors[right]) >= theme - (0.05 if same_project else 0):
            left_session = str((snapshot.provenance.get(left) or {}).get("session_id") or "")
            right_session = str((snapshot.provenance.get(right) or {}).get("session_id") or "")
            if left_session != right_session:
                clusters.append(sorted([left, right]))
    clusters.sort(key=lambda group: max(
        str((snapshot.provenance.get(memory_id) or {}).get("updated_at") or "")
        for memory_id in group
    ), reverse=True)
    selected = clusters[:max_clusters]
    deferred = clusters[max_clusters:]
    selected_ids = {memory_id for cluster in selected for memory_id in cluster}
    for cluster in deferred:
        for memory_id in cluster:
            if memory_id in selected_ids:
                continue
            timestamps = [
                (snapshot.provenance.get(memory_id) or {}).get("created_at"),
                (snapshot.provenance.get(memory_id) or {}).get("updated_at"),
                (snapshot.states.get(memory_id) or {}).get("updated_at"),
                *(row.get("seen_at") for row in encounters_by_memory.get(memory_id, [])),
            ]
            seed_at = min((value for value in timestamps if value), default=None)
            if seed_at:
                snapshot.deferred_min_at = min(snapshot.deferred_min_at or seed_at, seed_at)
    snapshot.deferred_clusters = deferred
    if deferred:
        deferred_ids = {
            memory_id for cluster in deferred for memory_id in cluster
        } - selected_ids
        snapshot.verification_queue = [
            memory_id for memory_id in snapshot.verification_queue
            if memory_id not in deferred_ids
        ]
    return selected


def _point_for_cache(snapshot: Snapshot, memory_id: str) -> dict:
    point = snapshot.points[memory_id]
    payload = point.get("payload") or point
    state = snapshot.states.get(memory_id) or {}
    artifact = snapshot.artifacts.get(memory_id) or {}
    return {
        "memory_id": memory_id,
        "hash": payload.get("hash"),
        "dream_state": payload.get("dream_state") or artifact.get("dream_state") or state.get("dream_state") or "active",
        "encounter_count": payload.get("encounter_count") or artifact.get("encounter_count") or state.get("encounter_count") or 1,
    }


def collect(
    cfg, *, qdrant=None, led=None, registries: Iterable | None = None,
    run_started_at: str | None = None, with_vector: bool = True,
    plan_cache: bool = False, limit_clusters: int | None = None, started_at=None,
) -> Snapshot:
    """Build a Stage 1 snapshot using only SQLite timestamps for seed selection."""
    from mem0_adapter import ledger as ledger_mod

    if limit_clusters is not None and (
        isinstance(limit_clusters, bool) or not isinstance(limit_clusters, int) or limit_clusters < 1
    ):
        raise ValueError("limit_clusters must be a positive integer")
    own_ledger = led is None
    led = led or ledger_mod.open_ledger(cfg)
    run_started_at = run_started_at or _now_iso()
    try:
        states, artifacts, lineage, encounters, watermark = _ledger_rows(led)
        provenance_rows, sessions = _registry_rows(cfg, registries)
        retrievals, latest_events = _evidence_rows(cfg, watermark)
        records = _qdrant_points(cfg, qdrant, with_vector=with_vector)
        snapshot = Snapshot(watermark_at=watermark)
        provenance_by_id: dict[str, dict] = {}
        provenance_conflicts: set[str] = set()
        for row in provenance_rows:
            memory_id = str(row["memory_id"])
            previous = provenance_by_id.get(memory_id)
            if previous is not None and (
                previous.get("data_dir") != row.get("data_dir")
                or previous.get("machine_id") != row.get("machine_id")
                or previous.get("session_id") != row.get("session_id")
            ):
                provenance_conflicts.add(memory_id)
                provenance_by_id.pop(memory_id, None)
            elif memory_id not in provenance_conflicts:
                provenance_by_id[memory_id] = row
        snapshot.provenance_conflicts = provenance_conflicts
        states_by_id = {str(row["memory_id"]): row for row in states}
        artifacts_by_id = {str(row["memory_id"]): row for row in artifacts}
        cooldown = int((getattr(cfg, "dream", {}) or {}).get("session_cooldown_seconds", 900))
        now = _parse_time(run_started_at) or datetime.now(timezone.utc)
        in_flight_sessions = set()
        for session in sessions:
            session_id = str(session.get("session_id") or "")
            data_dir = str(session.get("data_dir") or Path(cfg.data_dir))
            updated = _parse_time(session.get("updated_at") or session.get("session_updated_at"))
            event = _parse_time(latest_events.get((data_dir, session_id)))
            if (updated and (now - updated).total_seconds() < cooldown) or (
                event and (now - event).total_seconds() < cooldown
            ):
                in_flight_sessions.add((data_dir, session_id))
        # Evidence can outlive a registry session row.  Such a session is still
        # unfinished and its retrieval seeds must hold the watermark back.
        for (data_dir, session_id), event_at in latest_events.items():
            event = _parse_time(event_at)
            if event and (now - event).total_seconds() < cooldown:
                in_flight_sessions.add((str(data_dir), str(session_id)))
        for record in records:
            memory_id = str(record.get("id"))
            payload = record.get("payload") or {}
            if payload.get("user_id") != cfg.user_id:
                continue
            provenance = provenance_by_id.get(memory_id)
            state = states_by_id.get(memory_id)
            artifact = artifacts_by_id.get(memory_id)
            if memory_id in provenance_conflicts:
                classification = "unmanaged"
            elif payload.get("origin") == "dream" and artifact is None:
                classification = "unmanaged"
            elif payload.get("origin") == "dream":
                classification = "dream"
            elif provenance is not None:
                classification = "atomic"
            else:
                classification = "unmanaged"
            point = {"id": memory_id, "payload": payload, "vector": record.get("vector"), "classification": classification}
            snapshot.points[memory_id] = point
            snapshot.tokens[memory_id] = payload_ops.token(payload)
            vector = _vector(record)
            if vector is not None:
                snapshot.vectors[memory_id] = vector
            if provenance is not None:
                snapshot.provenance[memory_id] = provenance
            if state is not None:
                snapshot.states[memory_id] = state
            if artifact is not None:
                snapshot.artifacts[memory_id] = artifact
            if classification == "unmanaged":
                snapshot.unmanaged_count += 1
            if classification == "atomic" and provenance and (
                str(provenance.get("data_dir") or Path(cfg.data_dir)),
                str(provenance.get("session_id") or ""),
            ) in in_flight_sessions:
                snapshot.in_flight_ids.add(memory_id)
            if classification == "atomic" and provenance:
                session_key = (
                    str(provenance.get("data_dir") or Path(cfg.data_dir)),
                    str(provenance.get("session_id") or ""),
                )
                if session_key in in_flight_sessions:
                    snapshot.in_flight_ids.add(memory_id)
        snapshot.lineage = lineage
        snapshot.encounters = encounters
        try:
            import numpy as np
        except ImportError:
            np = None
        if np is not None and snapshot.vectors:
            dimension = len(next(iter(snapshot.vectors.values())))
            matrix = np.zeros((len(snapshot.vectors), dimension), dtype=np.float32)
            for index, (memory_id, value) in enumerate(snapshot.vectors.items()):
                try:
                    row = np.asarray(value, dtype=np.float32)
                except (TypeError, ValueError):
                    continue
                if row.ndim != 1 or len(row) != dimension or not np.isfinite(row).all():
                    continue
                norm = np.linalg.norm(row)
                if norm > 0:
                    matrix[index] = row / norm
            snapshot.vector_matrix = matrix
        snapshot.encounters_by_memory = {}
        for row in encounters:
            snapshot.encounters_by_memory.setdefault(str(row.get("memory_id") or ""), []).append(row)
        snapshot.access_counts = _access_counts(
            cfg, now - __import__("datetime").timedelta(days=int((getattr(cfg, "dream", {}) or {}).get("decay_after_days", 90)))
        )
        snapshot.scanned_count = len(snapshot.points)
        snapshot.sessions = sessions
        candidates: list[tuple[str, str]] = []
        for memory_id, point in snapshot.points.items():
            if point["classification"] != "atomic":
                continue
            provenance = provenance_by_id.get(memory_id) or {}
            state = states_by_id.get(memory_id)
            timestamps = [
                provenance.get("created_at"), provenance.get("updated_at"),
                (state or {}).get("updated_at"),
                *(row.get("seen_at") for row in snapshot.encounters_by_memory.get(memory_id, [])),
            ]
            seed_at = max((value for value in timestamps if value), default=None)
            if memory_id in snapshot.in_flight_ids and seed_at:
                snapshot.deferred_min_at = min(snapshot.deferred_min_at or seed_at, seed_at)
                continue
            if seed_at and (not watermark or seed_at >= watermark):
                candidates.append((seed_at, memory_id))
            if state is None or not state.get("epistemic_status") or state.get("last_dreamed_hash") != (point.get("payload") or {}).get("hash"):
                candidates.append((provenance.get("created_at") or run_started_at, memory_id))
        for session in sessions:
            session_at = session.get("updated_at") or session.get("session_updated_at")
            if session_at and (not watermark or session_at >= watermark):
                for memory_id in session.get("memory_ids") or []:
                    if memory_id in snapshot.points and str(memory_id) not in snapshot.in_flight_ids:
                        candidates.append((session_at, str(memory_id)))
        for artifact in artifacts:
            if artifact.get("stale"):
                memory_id = str(artifact["memory_id"])
                point = snapshot.points.get(memory_id)
                if point and point["classification"] == "dream" and not (point.get("payload") or {}).get("archived"):
                    snapshot.refresh_queue.append(memory_id)
        for retrieval in retrievals:
            memory_id = str(retrieval.get("memory_id") or "")
            if not memory_id or memory_id.startswith("orientation:"):
                continue
            session_id = str(retrieval.get("session_id") or "")
            data_dir = str(retrieval.get("data_dir") or Path(cfg.data_dir))
            if any(
                session == session_id and str(Path(directory)) == data_dir
                for directory, session in in_flight_sessions
            ):
                snapshot.deferred_min_at = min(snapshot.deferred_min_at or retrieval["injected_at"], retrieval["injected_at"])
                continue
            snapshot.recall_queue.append(retrieval)
        limit = int((getattr(cfg, "dream", {}) or {}).get("max_verifications_per_run", 40))
        candidates = list(dict.fromkeys(candidates))
        candidates.sort(key=lambda item: (item[0] or "", item[1]), reverse=True)
        snapshot.verification_queue = list(dict.fromkeys(
            memory_id for _, memory_id in candidates[:limit]
        ))
        if len(candidates) > limit:
            for deferred_at, _ in candidates[limit:]:
                if deferred_at:
                    snapshot.deferred_min_at = min(snapshot.deferred_min_at or deferred_at, deferred_at)
        snapshot.clusters = _cluster(
            snapshot, cfg, limit_clusters=limit_clusters, started_at=started_at,
        )
        selected_ids = {
            memory_id for cluster in snapshot.clusters for memory_id in cluster
        }
        deferred_ids = {
            memory_id for cluster in snapshot.deferred_clusters for memory_id in cluster
        } - selected_ids
        if deferred_ids:
            snapshot.verification_queue = [
                memory_id for memory_id in snapshot.verification_queue
                if memory_id not in deferred_ids
            ]
        cache_rows = _rows(led.con.execute(
            "SELECT cluster_key,status FROM dream_cluster_cache WHERE user_id=?", (led.user_id,)
        ))
        snapshot.cluster_cache = {row["cluster_key"]: row["status"] for row in cache_rows}
        # Plan mode cannot write dream_cluster_cache.  Its run summary is the
        # only permitted place to retain CLEAN statuses for the next plan.  An
        # apply run must never consume a plan-only cache entry.
        if plan_cache:
            latest = led.con.execute(
                "SELECT summary_json FROM dream_runs WHERE user_id=? AND mode='plan' AND status='PLANNED' "
                "AND summary_json IS NOT NULL ORDER BY started_at DESC LIMIT 1", (led.user_id,)
            ).fetchone()
            if latest:
                try:
                    summary_cache = (json.loads(latest[0]) or {}).get("cluster_cache") or {}
                    for key, status in summary_cache.items():
                        snapshot.cluster_cache.setdefault(str(key), str(status))
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
        for cluster in [*snapshot.clusters, *snapshot.deferred_clusters]:
            members = [_point_for_cache(snapshot, memory_id) for memory_id in cluster]
            key = cluster_key(
                cfg, pipeline_version="3.0.0", prompt_version="1",
                fast_model=str((getattr(cfg, "llm", {}) or {}).get("model") or ""),
                smart_model=str((getattr(cfg, "llm_smart", {}) or {}).get("model") or ""),
                members=members,
            )
            snapshot.cluster_keys[tuple(cluster)] = key
            if cluster in snapshot.clusters and snapshot.cluster_cache.get(key) == "CLEAN":
                snapshot.clean_clusters.append(cluster)
        snapshot.clusters = [cluster for cluster in snapshot.clusters if cluster not in snapshot.clean_clusters]
        snapshot.evaluated_clusters = [
            cluster for cluster in snapshot.clusters + snapshot.clean_clusters
            if cluster not in snapshot.deferred_clusters
        ]
        return snapshot
    finally:
        if own_ledger:
            led.close()


__all__ = ["Snapshot", "collect", "deferred_watermark", "cluster_key", "_cosine"]
