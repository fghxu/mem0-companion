"""Shared doubles and fixtures for the Memory Dreaming Phase 1A unit tests.

DESIGN-DREAM-003 Section 16.1. Every module added by Phase 1A is imported lazily
inside the fixture or test that needs it: while a module does not exist yet, that
test must fail on its own and must never abort collection of the existing suite.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# --------------------------------------------------------------------------- time helpers


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(offset_seconds: float = 0.0) -> str:
    return iso(now_utc() + timedelta(seconds=offset_seconds))


def md5(text: str) -> str:
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- FakeQdrantRest filter eval


def _match_condition(payload: dict, cond: dict) -> bool:
    key = cond.get("key")
    value = payload.get(key)
    if "match" in cond:
        spec = cond.get("match") or {}
        if "value" in spec:
            return value == spec["value"]
        if "any" in spec:
            if isinstance(value, list):
                return any(v in spec["any"] for v in value)
            return value in spec["any"]
        if "except" in spec:
            return value not in spec["except"]
        return True
    if "range" in cond:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        for op, bound in (cond.get("range") or {}).items():
            if op == "gt" and not value > bound:
                return False
            if op == "gte" and not value >= bound:
                return False
            if op == "lt" and not value < bound:
                return False
            if op == "lte" and not value <= bound:
                return False
        return True
    return True


def _match_clause(payload: dict, clause: dict) -> bool:
    if "key" in clause:
        return _match_condition(payload, clause)
    return _match_filter(payload, clause)


def _match_filter(payload: dict, flt: dict | None) -> bool:
    if not flt:
        return True
    must = flt.get("must") or []
    must_not = flt.get("must_not") or []
    should = flt.get("should") or []
    if any(not _match_clause(payload, c) for c in must):
        return False
    if any(_match_clause(payload, c) for c in must_not):
        return False
    if should and not any(_match_clause(payload, c) for c in should):
        return False
    return True


class FakeQdrantRest:
    """In-memory Qdrant REST double (DESIGN Section 16.1).

    Points are ``{id: payload}``. ``scroll_filtered`` evaluates ``must``,
    ``must_not`` and ``should`` with Qdrant match/range semantics. A missing key
    never matches a condition, so a legacy point without ``archived`` survives a
    ``must_not archived == true`` filter exactly like real Qdrant.
    """

    def __init__(self) -> None:
        self.points: dict[str, dict] = {}
        self.vectors: dict[str, list] = {}
        self.set_payload_calls: list[dict] = []
        self.upsert_calls: list[list[dict]] = []
        self.delete_payload_calls: list[dict] = []
        self.retrieve_calls: list[dict] = []
        self.scroll_filtered_calls: list[dict] = []
        self.index_calls: list[tuple[str, str]] = []
        self.snapshot_calls = 0
        self.for_cfg_calls: list[Any] = []
        self.fail_set_payload: Exception | None = None

    # -- test helpers -------------------------------------------------------
    def add_point(self, point_id: str, payload: dict, vector: list | None = None) -> None:
        self.points[str(point_id)] = copy.deepcopy(payload)
        if vector is not None:
            self.vectors[str(point_id)] = list(vector)

    def active_ids(self, *, user_id: str | None = None) -> set[str]:
        out = set()
        for pid, payload in self.points.items():
            if payload.get("archived") is True:
                continue
            if user_id is not None and payload.get("user_id") != user_id:
                continue
            out.add(pid)
        return out

    # -- QdrantRest surface -------------------------------------------------
    def points_count(self) -> int:
        return len(self.points)

    def _record(self, pid: str, with_vector: bool = False) -> dict:
        rec: dict[str, Any] = {"id": pid, "payload": copy.deepcopy(self.points[pid])}
        if with_vector:
            rec["vector"] = list(self.vectors.get(pid, []))
        return rec

    def retrieve(self, ids, with_vector: bool = False):
        ids = [str(i) for i in ids]
        self.retrieve_calls.append({"ids": list(ids), "with_vector": bool(with_vector)})
        return [self._record(pid, with_vector) for pid in ids if pid in self.points]

    def set_payload(self, payload, ids, wait: bool = True):
        ids = [str(i) for i in ids]
        self.set_payload_calls.append(
            {"payload": copy.deepcopy(payload), "ids": list(ids), "wait": bool(wait)}
        )
        if self.fail_set_payload is not None:
            raise self.fail_set_payload
        for pid in ids:
            if pid in self.points:
                self.points[pid].update(copy.deepcopy(payload))

    def delete_payload(self, keys, ids):
        ids = [str(i) for i in ids]
        self.delete_payload_calls.append({"keys": list(keys), "ids": list(ids)})
        for pid in ids:
            if pid in self.points:
                for key in keys:
                    self.points[pid].pop(key, None)

    def upsert(self, points):
        batch = copy.deepcopy(list(points))
        self.upsert_calls.append(batch)
        for point in batch:
            pid = str(point.get("id"))
            self.points[pid] = copy.deepcopy(point.get("payload") or {})
            if "vector" in point:
                self.vectors[pid] = point["vector"]

    def delete(self, ids):
        for pid in [str(i) for i in ids]:
            self.points.pop(pid, None)
            self.vectors.pop(pid, None)

    def scroll(self, limit: int = 256):
        for pid in list(self.points):
            yield self._record(pid)
            limit -= 1
            if limit <= 0:
                return

    def scroll_ids(self, point_ids):
        return self.retrieve(list(point_ids), with_vector=False)

    def scroll_filtered(self, flt, *, with_vector: bool = False, limit: int = 250):
        self.scroll_filtered_calls.append(
            {"filter": copy.deepcopy(flt), "with_vector": bool(with_vector), "limit": limit}
        )
        out = []
        for pid, payload in self.points.items():
            if _match_filter(payload, flt):
                out.append(self._record(pid, with_vector))
                if len(out) >= limit:
                    break
        return out

    def create_payload_index(self, field: str, schema: str):
        self.index_calls.append((field, schema))

    def ensure_payload_indexes(self, cfg):
        for field, schema in (("archived", "bool"), ("origin", "keyword"),
                              ("dream_state", "keyword"), ("categories", "keyword"),
                              ("project_id", "keyword"), ("tags", "keyword")):
            self.create_payload_index(field, schema)

    def snapshot(self) -> bool:
        self.snapshot_calls += 1
        return True


@pytest.fixture
def fake_qdrant(monkeypatch):
    """FakeQdrantRest wired into ``qdrant_rest.QdrantRest.for_cfg``."""
    from mem0_adapter import qdrant_rest

    fake = FakeQdrantRest()

    def _for_cfg(cls, cfg):
        fake.for_cfg_calls.append(cfg)
        return fake

    monkeypatch.setattr(qdrant_rest.QdrantRest, "for_cfg", classmethod(_for_cfg))
    return fake


# --------------------------------------------------------------------------- FakeMemory


class FakeEmbeddingModel:
    """Deterministic hash vector; records ``embed(text, action)`` calls."""

    def __init__(self, dims: int = 4) -> None:
        self.dims = dims
        self.embed_calls: list[tuple[str, str]] = []

    def embed(self, text, action="add"):
        self.embed_calls.append((str(text), action))
        digest = hashlib.sha256(str(text).encode("utf-8")).digest()
        return [b / 255.0 for b in digest[: self.dims]]


class FakeVectorStore:
    """Mem0 vector_store surface over FakeQdrantRest."""

    def __init__(self, qdrant: FakeQdrantRest) -> None:
        self.qdrant = qdrant
        self.insert_calls: list[dict] = []
        self.get_calls: list[str] = []
        self.update_calls: list[dict] = []
        self.delete_calls: list[str] = []

    def insert(self, vectors, payloads, ids):
        points = [{"id": str(i), "vector": v, "payload": copy.deepcopy(p)}
                  for i, v, p in zip(ids, vectors, payloads)]
        self.insert_calls.append({"ids": [str(i) for i in ids]})
        self.qdrant.upsert(points)

    def get(self, vector_id, with_vector: bool = False):
        self.get_calls.append(str(vector_id))
        rows = self.qdrant.retrieve([str(vector_id)], with_vector=with_vector)
        return rows[0] if rows else None

    def update(self, vector_id=None, payload=None, **kw):
        self.update_calls.append({"id": vector_id, "payload": copy.deepcopy(payload or {})})
        self.qdrant.set_payload(copy.deepcopy(payload or {}), [str(vector_id)], wait=True)

    def delete(self, vector_id=None, **kw):
        self.delete_calls.append(str(vector_id))
        self.qdrant.delete([str(vector_id)])


class FakeMemory:
    """In-memory Mem0 ``Memory`` double backed by FakeQdrantRest (DESIGN Section 16.1).

    ``add`` records every call and mirrors the mem0 2.2.1 add-only behaviour:
    one ADD per call unless ``scripted_add`` scripts the batches. Every added
    point is written into ``qdrant`` with ``created_at``/``updated_at`` and the
    passed metadata, so payload_ops and reinforce see a consistent store.
    """

    def __init__(self, qdrant: FakeQdrantRest | None = None) -> None:
        self.qdrant = qdrant if qdrant is not None else FakeQdrantRest()
        self.vector_store = FakeVectorStore(self.qdrant)
        self.embedding_model = FakeEmbeddingModel()
        self.add_calls: list[dict] = []
        self.update_calls: list[dict] = []
        self.delete_calls: list[str] = []
        self.search_calls: list[dict] = []
        self.get_all_calls: list[dict] = []
        self.scripted_add: list[dict] | None = None
        self.search_results: list[dict] = []
        self.all_memories: list[dict] = []
        self.fail_add: Exception | None = None
        self.fail_update: Exception | None = None
        self.fail_delete: Exception | None = None
        self._seq = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None,
            prompt=None, infer=True, **kw):
        self.add_calls.append({
            "messages": copy.deepcopy(messages), "user_id": user_id, "run_id": run_id,
            "metadata": copy.deepcopy(metadata or {}), "prompt": prompt, "infer": infer,
        })
        if self.fail_add is not None:
            raise self.fail_add
        if self.scripted_add is not None:
            batch = self.scripted_add.pop(0) if self.scripted_add else {"results": []}
            results = copy.deepcopy(batch.get("results", []))
        else:
            self._seq += 1
            text = next((m.get("content", "") for m in messages
                         if isinstance(m, dict) and m.get("role") == "user"), "")
            if not text and messages and isinstance(messages[0], dict):
                text = messages[0].get("content", "")
            results = [{"id": f"mem-{self._seq}", "event": "ADD",
                        "memory": text, "hash": md5(text)}]
        now = utc_iso()
        for item in results:
            eid = str(item.get("id") or "")
            if not eid:
                continue
            event = item.get("event")
            text = item.get("memory") or ""
            if event == "ADD":
                payload = {"data": text, "hash": item.get("hash") or md5(text),
                           "created_at": now, "updated_at": now}
                if user_id is not None:
                    payload["user_id"] = user_id
                if run_id is not None:
                    payload["run_id"] = run_id
                payload.update(copy.deepcopy(metadata or {}))
                self.qdrant.add_point(eid, payload)
            elif event == "UPDATE" and eid in self.qdrant.points:
                self.qdrant.points[eid].update(
                    {"data": text, "hash": item.get("hash") or md5(text), "updated_at": now}
                )
        return {"results": results}

    def update(self, memory_id, *, text=None, data=None, metadata=None, **kw):
        self.update_calls.append({"id": str(memory_id), "text": text,
                                  "metadata": copy.deepcopy(metadata)})
        if self.fail_update is not None:
            raise self.fail_update
        new_text = text if text is not None else (data or "")
        pid = str(memory_id)
        if pid in self.qdrant.points:
            self.qdrant.points[pid].update(
                {"data": new_text, "hash": md5(new_text), "updated_at": utc_iso()}
            )
            if metadata:
                for key, value in metadata.items():
                    if value is not None:
                        self.qdrant.points[pid][key] = value
        return {"memory": new_text}

    def delete(self, memory_id, **kw):
        self.delete_calls.append(str(memory_id))
        if self.fail_delete is not None:
            raise self.fail_delete
        self.qdrant.delete([str(memory_id)])
        return {"status": "ok"}

    def search(self, query, *, filters=None, top_k=5, **kw):
        self.search_calls.append({"query": query, "filters": copy.deepcopy(filters),
                                  "top_k": top_k})
        return {"results": copy.deepcopy(self.search_results)}

    def get_all(self, *, filters=None, top_k=20, **kw):
        self.get_all_calls.append({"filters": copy.deepcopy(filters), "top_k": top_k})
        return {"results": copy.deepcopy(self.all_memories)}


@pytest.fixture
def fake_memory(fake_qdrant, monkeypatch):
    """FakeMemory wired into llm_provider.memory and local_swap.memory."""
    from mem0_adapter import llm_provider, local_swap

    fake = FakeMemory(fake_qdrant)
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(local_swap, "memory", lambda cfg=None: fake)
    return fake


# --------------------------------------------------------------------------- FakeSearcher


class FakeSearcher:
    """Scripted searcher double honouring exclude_archived / exclude_origins.

    Scores are scripted: ``scores`` maps point id -> cosine, ``score_fn(text, id,
    payload)`` wins when given, otherwise ``default_score`` applies. Points come
    from ``points`` (explicit payload dicts) or, when omitted, ``qdrant.points``.
    """

    topology = {"embed_model": "BAAI/bge-small-en-v1.5", "host": "127.0.0.1",
                "port": 6333, "collection": "mem0", "dims": 4}

    def __init__(self, qdrant: FakeQdrantRest | None = None, points=None, scores=None,
                 default_score: float = 0.95, score_fn=None) -> None:
        self.qdrant = qdrant
        self._points = list(points or [])
        self.scores = scores
        self.default_score = default_score
        self.score_fn = score_fn
        self.calls: list[dict] = []
        self.warms = 0

    def warm(self) -> None:
        self.warms += 1

    def _payloads(self):
        out = []
        if self._points:
            for p in self._points:
                if "payload" in p:
                    out.append((str(p.get("id")), copy.deepcopy(p.get("payload") or {})))
                else:
                    out.append((str(p.get("id")), copy.deepcopy(p)))
        elif self.qdrant is not None:
            for pid, payload in self.qdrant.points.items():
                out.append((str(pid), copy.deepcopy(payload)))
        return out

    def _score(self, text: str, pid: str, payload: dict) -> float:
        if self.score_fn is not None:
            return float(self.score_fn(text, pid, payload))
        if isinstance(self.scores, dict):
            return float(self.scores.get(pid, self.default_score))
        if self.scores is not None:
            return float(self.scores)
        return float(self.default_score)

    @staticmethod
    def _filter_match(payload: dict, filters: dict | None) -> bool:
        if not filters:
            return True
        for key, value in filters.items():
            if key in ("AND", "$and"):
                if not all(FakeSearcher._filter_match(payload, sub) for sub in value):
                    return False
            elif key in ("OR", "$or"):
                if not any(FakeSearcher._filter_match(payload, sub) for sub in value):
                    return False
            elif key in ("NOT", "$not"):
                if any(FakeSearcher._filter_match(payload, sub) for sub in value):
                    return False
            elif isinstance(value, dict):
                if "contains" in value:
                    field_val = payload.get(key)
                    if isinstance(field_val, list):
                        if value["contains"] not in field_val:
                            return False
                    elif str(value["contains"]) not in str(field_val or ""):
                        return False
                elif payload.get(key) != value.get("eq"):
                    return False
            elif isinstance(value, list):
                if payload.get(key) not in value:
                    return False
            elif payload.get(key) != value:
                return False
        return True

    def _run(self, kind, text, filters, limit, threshold, exclude_archived,
             exclude_origins):
        self.calls.append({
            "kind": kind, "query": text, "filters": copy.deepcopy(filters),
            "limit": limit, "threshold": threshold,
            "exclude_archived": bool(exclude_archived),
            "exclude_origins": tuple(exclude_origins or ()),
        })
        hits = []
        for pid, payload in self._payloads():
            if not self._filter_match(payload, filters):
                continue
            if exclude_archived and payload.get("archived") is True:
                continue
            if payload.get("origin") in tuple(exclude_origins or ()):
                continue
            score = self._score(text, pid, payload)
            if score < threshold:
                continue
            hits.append({
                "id": pid, "memory": payload.get("data", ""), "score": score,
                "semantic_score": score, "created_at": payload.get("created_at"),
                "metadata": copy.deepcopy(payload),
            })
        hits.sort(key=lambda h: h["score"], reverse=True)
        return hits[:limit]

    def search(self, query, *, filters, limit, threshold=0.1, exclude_archived=True,
               exclude_origins=()):
        return self._run("search", query, filters, limit, threshold,
                         exclude_archived, exclude_origins)

    def search_similar(self, text, *, filters, limit, threshold=0.0, exclude_archived=True,
                       exclude_origins=()):
        return self._run("search_similar", text, filters, limit, threshold,
                         exclude_archived, exclude_origins)


# --------------------------------------------------------------------------- sibling data dirs


@pytest.fixture
def sibling_dirs(tmp_path):
    """Two harness data dirs under one parent plus the shared dir (Section 16.1.5)."""
    from mem0_adapter import config as config_mod
    from mem0_adapter.provenance import Registry
    import memory_core

    base = tmp_path / ".mem0"
    copilot = base / "vscode-copilot-plugin"
    claude = base / "claude-code-plugin"
    shared = base / "shared"
    for directory in (copilot, claude):
        directory.mkdir(parents=True, exist_ok=True)
        reg = Registry(directory / "provenance.db")
        reg.close()
        store = memory_core.EvidenceStore(directory / "evidence.sqlite3")
        store.close()
    shared.mkdir(parents=True, exist_ok=True)
    env = {"MEM0_USER_ID": "test-user"}
    return SimpleNamespace(
        base=base, copilot_dir=copilot, claude_dir=claude, shared_dir=shared,
        copilot_cfg=config_mod.load_config(data_dir=copilot, env=env),
        claude_cfg=config_mod.load_config(data_dir=claude, env=env),
    )


# --------------------------------------------------------------------------- config factory


@pytest.fixture
def make_cfg(tmp_path):
    """Factory for deterministic Config objects under tmp_path."""
    from mem0_adapter.config import load_config

    def _make(*, env=None, config_json=None, name="data", data_dir=None):
        path = Path(data_dir) if data_dir is not None else tmp_path / name
        if config_json is not None:
            path.mkdir(parents=True, exist_ok=True)
            (path / "config.json").write_text(json.dumps(config_json), encoding="utf-8")
        full_env = {"MEM0_USER_ID": "test-user"}
        if env:
            full_env.update(env)
        return load_config(data_dir=path, env=full_env)

    return _make


# --------------------------------------------------------------------------- transcript writers


class CopilotTranscript:
    """Incremental Copilot ``events.jsonl`` writer for multi-flush fixtures."""

    def __init__(self, session_dir: Path, session_id: str, *, cwd: str = "C:/proj",
                 start_time: str = "2026-12-13T10:00:00Z", include_start: bool = True):
        self.dir = Path(session_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "events.jsonl"
        self.path.write_text("", encoding="utf-8")
        self.session_id = session_id
        self.cwd = cwd
        self.start_time = start_time
        self._ts = 0
        if include_start:
            self.session_start()

    def _next_ts(self) -> str:
        base = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
        self._ts += 5
        return iso(base + timedelta(seconds=self._ts))

    @property
    def offset(self) -> int:
        return self.path.stat().st_size

    @property
    def bytes(self) -> bytes:
        return self.path.read_bytes()

    def append(self, events: list[dict]) -> int:
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            for ev in events:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        return self.offset

    def session_start(self, start_time: str | None = None) -> int:
        stamp = start_time or self.start_time
        return self.append([{
            "type": "session.start", "timestamp": stamp,
            "data": {"sessionId": self.session_id, "startTime": stamp,
                     "producer": "vscode-copilot-migration",
                     "context": {"cwd": self.cwd}},
        }])

    def user(self, text: str) -> int:
        return self.append([{"type": "user.message", "timestamp": self._next_ts(),
                             "data": {"content": text}}])

    def assistant(self, text: str, *, tool_requests: list[dict] | None = None) -> int:
        return self.append([{"type": "assistant.message", "timestamp": self._next_ts(),
                             "data": {"content": text,
                                      "toolRequests": tool_requests or []}}])

    def tool_start(self, call_id: str, tool_name: str,
                   arguments: dict | None = None) -> int:
        return self.append([{"type": "tool.execution_start", "timestamp": self._next_ts(),
                             "data": {"toolCallId": call_id, "toolName": tool_name,
                                      "arguments": arguments or {}}}])

    def tool_complete(self, call_id: str, result: Any = "", *, success: bool = True,
                      error: str = "") -> int:
        return self.append([{"type": "tool.execution_complete", "timestamp": self._next_ts(),
                             "data": {"toolCallId": call_id, "success": success,
                                      "result": result, "error": error}}])

    def turn(self, user_text: str, assistant_text: str = "") -> int:
        self.user(user_text)
        if assistant_text:
            self.assistant(assistant_text)
        return self.offset

    def hook_input(self) -> dict:
        return {"session_id": self.session_id, "cwd": self.cwd,
                "transcript_path": str(self.path),
                "_capture_context": {"parser": "copilot-events"}}


class ClaudeTranscript:
    """Incremental Claude Code JSONL writer (uuid/parentUuid chain)."""

    def __init__(self, path: Path, session_id: str, *, cwd: str = "C:/proj"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")
        self.session_id = session_id
        self.cwd = cwd
        self._n = 0
        self._last_uuid: str | None = None

    def _entry(self, role: str, text: str, ts: str) -> dict:
        self._n += 1
        uid = f"{role}-{self._n}"
        obj = {"type": role, "uuid": uid, "parentUuid": self._last_uuid,
               "sessionId": self.session_id, "timestamp": ts, "cwd": self.cwd,
               "message": {"role": role, "content": text}}
        self._last_uuid = uid
        return obj

    @property
    def offset(self) -> int:
        return self.path.stat().st_size

    @property
    def bytes(self) -> bytes:
        return self.path.read_bytes()

    def append(self, obj: dict) -> int:
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        return self.offset

    def user(self, text: str, ts: str = "2026-12-13T10:00:00Z") -> int:
        return self.append(self._entry("user", text, ts))

    def assistant(self, text: str, ts: str = "2026-12-13T10:00:05Z") -> int:
        return self.append(self._entry("assistant", text, ts))

    def hook_input(self) -> dict:
        return {"session_id": self.session_id, "cwd": self.cwd,
                "transcript_path": str(self.path),
                "_capture_context": {"parser": "claude-code-jsonl"}}


@pytest.fixture
def copilot_transcript(tmp_path):
    """Factory: CopilotTranscript(session_id) under tmp_path/<session_id>/."""
    def _make(session_id: str, **kw):
        directory = tmp_path / "session-state" / session_id
        return CopilotTranscript(directory, session_id, **kw)

    return _make


@pytest.fixture
def claude_transcript(tmp_path):
    """Factory: ClaudeTranscript(session_id)."""
    def _make(session_id: str, **kw):
        return ClaudeTranscript(tmp_path / "claude" / f"{session_id}.jsonl", session_id, **kw)

    return _make


# --------------------------------------------------------------------------- lock holder helper (spawn targets)


def hold_lock_target(path: str, ready_q, duration: float = 60.0) -> None:
    """Module-level spawn target: take a FileLock and hold it until killed."""
    from mem0_adapter import locks

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with locks.FileLock(Path(path), timeout=15.0):
        ready_q.put("locked")
        time.sleep(duration)


def wait_lock_target(path: str, timeout: float, result_q) -> None:
    """Module-level spawn target: wait for a FileLock and report the outcome."""
    from mem0_adapter import locks

    started = time.monotonic()
    try:
        with locks.FileLock(Path(path), timeout=timeout):
            result_q.put(("acquired", time.monotonic() - started))
    except locks.LockTimeout:
        result_q.put(("timeout", time.monotonic() - started))


def wait_lock_target_signal(path: str, timeout: float, result_q) -> None:
    """Report that the child is about to wait, then behave like wait_lock_target."""
    result_q.put(("waiting", 0.0))
    wait_lock_target(path, timeout, result_q)


class LockHolder:
    def __init__(self, path: Path, proc, ready_q) -> None:
        self.path = Path(path)
        self.proc = proc
        self.ready_q = ready_q

    def stop(self) -> None:
        try:
            if self.proc.is_alive():
                self.proc.terminate()
            self.proc.join(10)
            if self.proc.is_alive():
                self.proc.kill()
                self.proc.join(5)
        finally:
            try:
                self.ready_q.close()
            except Exception:  # noqa: BLE001
                pass


@pytest.fixture
def lock_holder():
    """Spawn a child process that holds a FileLock on a path; cleanup guaranteed."""
    import multiprocessing as mp

    created: list[LockHolder] = []

    def _start(path: Path) -> LockHolder:
        ctx = mp.get_context("spawn")
        ready = ctx.Queue()
        proc = ctx.Process(target=hold_lock_target, args=(str(path), ready))
        proc.start()
        status = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if not proc.is_alive():
                raise AssertionError(
                    f"lock holder process exited early (exitcode={proc.exitcode})")
            try:
                status = ready.get(timeout=0.2)
                break
            except Exception:  # noqa: BLE001 - keep polling until ready or dead
                continue
        assert status == "locked", "child process did not acquire the lock"
        holder = LockHolder(path, proc, ready)
        created.append(holder)
        return holder

    yield _start
    for holder in created:
        holder.stop()


def wait_for_lock(path: Path, timeout: float) -> tuple[str, float]:
    """Run ``wait_lock_target`` in a spawned process and return (status, elapsed)."""
    import multiprocessing as mp

    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=wait_lock_target, args=(str(path), timeout, queue))
    proc.start()
    try:
        deadline = time.monotonic() + max(30.0, timeout + 20.0)
        while time.monotonic() < deadline:
            if not proc.is_alive():
                raise AssertionError(
                    f"lock waiter process exited early (exitcode={proc.exitcode})")
            try:
                return queue.get(timeout=0.2)
            except Exception:  # noqa: BLE001 - keep polling until a result or death
                continue
        raise AssertionError("lock waiter did not report a result")
    finally:
        try:
            if proc.is_alive():
                proc.terminate()
            proc.join(10)
            if proc.is_alive():
                proc.kill()
                proc.join(5)
        finally:
            try:
                queue.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- shared test helpers


def seed_session_row(registry, machine: str, session_id: str, *,
                     session_start: str = "2026-01-01T00:00:00Z",
                     title: str | None = None,
                     project_id: str = "proj-alpha",
                     workspace_path: str = "C:/proj") -> dict:
    return registry.upsert_session(machine, session_id, {
        "origin": "live", "source_agent": "vscode-copilot", "host": "vscode",
        "parser": "copilot-events", "parser_version": "1",
        "workspace_path": workspace_path, "project_id": project_id,
        "session_start": session_start, "title": title or f"session {session_id}",
    })


def backdate_memory_created(registry, memory_id: str, created_at: str) -> None:
    """Pin a registry row's created_at (the reinforce age comparison uses it)."""
    registry.con.execute("UPDATE memories SET created_at=? WHERE memory_id=?",
                         (created_at, memory_id))
    registry.con.commit()


def ledger_con(led):
    """The sqlite connection of a Ledger instance (accepts .con/.conn/.connection)."""
    for name in ("con", "conn", "connection"):
        con = getattr(led, name, None)
        if con is not None:
            return con
    raise AssertionError("Ledger exposes no sqlite connection (.con/.conn/.connection)")
