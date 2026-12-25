"""Recall cold path (DESIGN §12.1). Minimal imports: fastembed (dense + BM25 sparse),
urllib (Qdrant REST), sqlite3 (via the caller's store). **Never imports mem0.**

The scoring is a faithful port of the installed stack's hybrid retrieval
(``mem0.utils.scoring`` + ``Memory._search_vector_store``) so results match
``memory().search`` to within float noise (TC-REC-01). Because spaCy is not installed in
the stack, ``lemmatize_for_bm25`` is a passthrough and ``extract_entities`` returns no
entities — so the active signals are semantic + BM25 only (max_possible = 2.0), which is
exactly what this module reproduces. If spaCy is ever added to the stack, parity drifts;
TC-REC-01 is the guard.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import tags as tags_mod

# ----------------------------------------------------------------- stack topology


# Fallbacks that keep the cold path alive when a stack ships no config.json.
_TOPOLOGY_DEFAULTS = {
    "host": "127.0.0.1",
    "port": 6333,
    "collection": "mem0",
    "embed_model": "BAAI/bge-small-en-v1.5",
    "dims": 384,
}


def load_topology(cfg) -> dict:
    """Resolve the Qdrant + embedder topology for the cold recall path.

    Layering (later wins): built-in defaults -> the mem0-install ``config.json``
    (when that file exists) -> the ``stack_topology`` overrides in the adapter's own
    config. A stack that wires its gateway in code instead of a ``config.json`` is
    therefore still usable: set ``stack_topology`` and no stack file is needed.

    Returns ``{host, port, collection, embed_model, dims}``. Never imports mem0.
    """
    topo = dict(_TOPOLOGY_DEFAULTS)

    root = Path(getattr(cfg, "mem0_install", "") or "")
    cfg_path = root / "config.json"
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        vs = raw.get("vector_store", {}).get("config", {}) or {}
        emb = raw.get("embedder", {}).get("config", {}) or {}
        topo.update(
            {
                "host": vs.get("host") or topo["host"],
                "port": int(vs.get("port") or topo["port"]),
                "collection": vs.get("collection_name") or topo["collection"],
                "embed_model": emb.get("model") or topo["embed_model"],
                "dims": int(
                    emb.get("embedding_dims")
                    or vs.get("embedding_model_dims")
                    or topo["dims"]
                ),
            }
        )

    overrides = getattr(cfg, "get", lambda _k, d=None: d)("stack_topology", {}) or {}
    for key in _TOPOLOGY_DEFAULTS:
        value = overrides.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        topo[key] = int(value) if key in ("port", "dims") else str(value)
    return topo


# ----------------------------------------------------------------- filter port (REST)


def _field_condition(key: str, value) -> dict | None:
    """Port of Qdrant._build_field_condition -> REST-JSON condition dict."""
    if not isinstance(value, dict):
        if value == "*":
            return None
        if isinstance(value, list):
            return {"key": key, "match": {"any": value}}
        return {"key": key, "match": {"value": value}}

    ops = set(value.keys())
    range_ops = ops & {"gt", "gte", "lt", "lte"}
    if range_ops:
        rng = {op: value[op] for op in range_ops}
        return {"key": key, "range": rng}
    if "eq" in value:
        return {"key": key, "match": {"value": value["eq"]}}
    if "ne" in value:
        return {"key": key, "match": {"except": [value["ne"]]}}
    if "in" in value:
        return {"key": key, "match": {"any": value["in"]}}
    if "nin" in value:
        return {"key": key, "match": {"except": value["nin"]}}
    if "contains" in value or "icontains" in value:
        text = value.get("icontains", value.get("contains"))
        return {"key": key, "match": {"text": text}}
    raise ValueError(f"Unsupported filter operator(s) for field '{key}': {ops}")


def build_qdrant_filter(filters: dict) -> dict | None:
    """Port of Qdrant._create_filter -> REST-JSON filter (must/should/must_not)."""
    if not filters:
        return None
    key_map = {"$or": "OR", "$not": "NOT", "$and": "AND"}
    normalized: dict[str, Any] = {}
    for k, v in filters.items():
        normalized.setdefault(key_map.get(k, k), v)

    must: list[dict] = []
    should: list[dict] = []
    must_not: list[dict] = []
    for key, value in normalized.items():
        if key == "AND":
            for sub in value:
                built = build_qdrant_filter(sub)
                if built:
                    must.append(built)
        elif key == "OR":
            for sub in value:
                built = build_qdrant_filter(sub)
                if built:
                    should.append(built)
        elif key == "NOT":
            for sub in value:
                built = build_qdrant_filter(sub)
                if built:
                    must_not.append(built)
        else:
            cond = _field_condition(key, value)
            if cond is not None:
                must.append(cond)

    if not (must or should or must_not):
        return None
    out: dict[str, Any] = {}
    if must:
        out["must"] = must
    if should:
        out["should"] = should
    if must_not:
        out["must_not"] = must_not
    return out


def with_exclusions(
    flt: dict | None, *, exclude_archived: bool = True,
    exclude_origins: tuple[str, ...] = (),
) -> dict | None:
    """Append lifecycle exclusions without mutating the caller's filter."""
    extra = []
    if exclude_archived:
        extra.append({"key": "archived", "match": {"value": True}})
    for origin in exclude_origins:
        extra.append({"key": "origin", "match": {"value": origin}})
    if not extra:
        return flt
    out = dict(flt or {})
    out["must_not"] = list(out.get("must_not") or []) + extra
    return out


# ----------------------------------------------------------------- scoring port


def get_bm25_params(num_terms: int) -> tuple[float, float]:
    """Port of mem0.utils.scoring.get_bm25_params (query-length-adaptive sigmoid)."""
    if num_terms <= 3:
        return 5.0, 0.7
    elif num_terms <= 6:
        return 7.0, 0.6
    elif num_terms <= 9:
        return 9.0, 0.5
    elif num_terms <= 15:
        return 10.0, 0.5
    return 12.0, 0.5


def normalize_bm25(raw_score: float, midpoint: float, steepness: float) -> float:
    """Port of mem0.utils.scoring.normalize_bm25 (logistic sigmoid to [0,1])."""
    return 1.0 / (1.0 + math.exp(-steepness * (raw_score - midpoint)))


def score_and_rank(semantic_results: list[dict], *, bm25_scores: dict[str, float],
                   threshold: float, top_k: int,
                   entity_boosts: dict[str, float] | None = None) -> list[dict]:
    """Port of mem0.utils.scoring.score_and_rank (additive hybrid).

    ``threshold`` gates the *semantic* score before combining. combined =
    (semantic + bm25 + entity) / max_possible, where max_possible adapts to active
    signals (1.0 / 2.0 / 2.5). With spaCy absent, entity_boosts is empty.
    """
    entity_boosts = entity_boosts or {}
    has_bm25 = bool(bm25_scores)
    has_entity = bool(entity_boosts)
    max_possible = 1.0
    if has_bm25:
        max_possible += 1.0
    if has_entity:
        max_possible += 0.5

    scored: list[dict] = []
    for result in semantic_results:
        mem_id = result.get("id")
        if mem_id is None:
            continue
        semantic_score = result.get("score") or 0.0
        if semantic_score < threshold:
            continue
        mid = str(mem_id)
        raw_combined = semantic_score + bm25_scores.get(mid, 0.0) + entity_boosts.get(mid, 0.0)
        combined = min(raw_combined / max_possible, 1.0)
        scored.append({
            "id": mid, "score": combined, "semantic": semantic_score,
            "payload": result.get("payload"),
        })

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


# ----------------------------------------------------------------- §5.5 ranking


def _parse_iso(raw) -> datetime | None:
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when


def _age_days(meta: dict, created_at: str | None) -> float:
    best = None
    for raw in (meta.get("last_seen_at"), meta.get("session_start") or created_at):
        when = _parse_iso(raw)
        if when is not None and (best is None or when > best):
            best = when
    if best is None:
        return 3650.0
    return max(0.0, (datetime.now(timezone.utc) - best).total_seconds() / 86400.0)


def rank(
    memories: list[dict],
    *,
    current_project: str | None,
    cfg=None,
    query: str = "",
    query_tags: list[str] | None = None,
) -> list[dict]:
    """final = min(1.0, 0.65*vector + 0.25*recency + 0.10*project + tag bonuses).

    ``vector`` is the hybrid score from :func:`score_and_rank`. Recency uses
    ``metadata.session_start`` (ADR-011: never ``created_at`` when session_start exists).

    RF-11 tag boost: memories whose ``metadata.tags`` overlap the query's explicit
    hashtags (``query_tags`` + inline ``#hashtags``) get up to +0.24, and overlap
    with plain query words up to +0.12. Untagged memories get 0.0 bonuses, so the
    pre-existing formula and ordering are preserved exactly.
    """
    explicit_ht = set(tags_mod.normalize_tags(query_tags)) | set(
        tags_mod.extract_hashtags(query or "")
    )
    query_words = {
        w for w in re.findall(r"[a-z0-9._/-]{3,}", (query or "").lower())
    } - explicit_ht

    scored: list[tuple[float, dict]] = []
    for m in memories:
        try:
            vector = min(max(float(m.get("score", 0.0)), 0.0), 1.0)
        except (TypeError, ValueError):
            vector = 0.0
        meta = m.get("metadata") or {}
        recency = math.exp(-_age_days(meta, m.get("created_at")) / 365.0)
        project = 1.0 if current_project and meta.get("project_id") == current_project else 0.0
        base = 0.65 * vector + 0.25 * recency + 0.10 * project
        mem_tags = set(tags_mod.normalize_tags(meta.get("tags")))
        ht_bonus = min(0.24, 0.12 * len(mem_tags & explicit_ht))
        kw_bonus = min(0.12, 0.05 * len(mem_tags & query_words))
        try:
            count = int(meta.get("encounter_count") or 1)
        except (TypeError, ValueError):
            count = 1
        recurrence = min(0.06, 0.02 * math.log2(count)) if count >= 2 else 0.0
        try:
            decay = min(1.0, max(0.40, float(meta.get("decay_factor") or 1.0)))
        except (TypeError, ValueError):
            decay = 1.0
        status = meta.get("epistemic_status")
        weight = 0.95 if status == "inferred" else 0.97 if status == "unverifiable" else 1.0
        final = min(1.0, (base + ht_bonus + kw_bonus + recurrence) * decay * weight)
        scored.append((final, m))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [m for _, m in scored]


def dedupe_same_session(
    memories: list[dict],
    *,
    max_per_session: int = 1,
    sibling_min_score: float = 0.72,
) -> list[dict]:
    """Cap memories per source session (DESIGN §12.1, RF-15).

    Input is assumed already ranked (descending). With the bare default
    (``max_per_session=1``) this is the original one-per-session rule. With a
    higher cap, a sibling beyond the first is kept only while its score is at
    least ``sibling_min_score``. ``manual-*`` sessions and ``memory_add``
    memories are explicit user writes and are always kept (never collapsed).
    """
    seen_counts: dict[str, int] = {}
    out: list[dict] = []
    for m in memories:
        meta = m.get("metadata") or {}
        sid = str(meta.get("session_id") or m.get("run_id") or "")
        if not sid:
            out.append(m)
            continue
        if meta.get("memory_source") == "memory_add" or sid.startswith("manual-"):
            out.append(m)
            continue
        count = seen_counts.get(sid, 0)
        try:
            score = float(m.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        if count == 0 or (count < max_per_session and score >= sibling_min_score):
            out.append(m)
            seen_counts[sid] = count + 1
    return out


# ----------------------------------------------------------------- §6.2 output contract


RECALL_HEADING = "Mem0 recalled memories from earlier work:"
# Kept for import compatibility; the footer is now built per-memory by
# format_recall (DESIGN §6.1) — never a fabricated copilot command.
RESUME_FOOTER = "Reopen a source chat: copilot --resume {full_id}"


def _collapse(text: str) -> str:
    import re

    return re.sub(r"\s+", " ", text or "").strip()


def _workspace_tail(path) -> str:
    text = str(path or "").strip()
    if not text:
        return "unknown"
    parts = [p for p in text.replace("/", "\\").split("\\") if p]
    tail = "\\".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
    return f"…\\{tail}" if len(parts) > 2 else text


def _reopen_field(m: dict, meta: dict, key: str):
    """Reopen fields ride at the top level (producer attaches them); tolerate meta."""
    if m.get(key) is not None:
        return m.get(key)
    return meta.get(key)


def _recall_footer(full_id: str | None, command, archive, reason,
                   kind: str | None = None, host: str = "") -> str:
    """Host-accurate footer (DESIGN §5.1).

    A recorded VS Code host has no external chat URI, so a legacy
    ``reopen_command`` field on an older payload is ignored — otherwise a stale
    ``copilot --resume`` would reappear as an IDE reopen claim.
    """
    if host == "vscode":
        command = None
    if kind == "terminal-cli" and command:
        return f"Reopen a source chat: {command}"
    if archive:
        return f"Open the archived source: {archive}"
    if full_id:
        return (f"Source chat cannot be reopened from this record "
                f"({reason or 'no verified reopen path'}). Tell the user; "
                f"do not probe VS Code or .copilot storage.")
    return ""


def format_recall(memories: list[dict], cfg, *, budget=None) -> str:
    """Render the §6.2 contract within ``max_context_chars`` (footer included).

    The footer describes the memory that supplied ``full_id`` — never mix a
    session id from one memory with another's host/command/archive, and never
    fabricate a resume command (DESIGN §6.1).
    """
    budget = (
        min(max(getattr(cfg, "max_context_chars", 4000), 1000), 10000)
        if budget is None else max(0, int(budget))
    )
    if not memories:
        return ""
    full_id: str | None = None
    footer_command = footer_archive = footer_reason = None
    footer_kind = footer_host = None
    body_lines: list[str] = []
    prev_sid: str | None = None
    for m in memories:
        text = _collapse(m.get("memory") or m.get("text") or "")
        if not text:
            continue
        meta = m.get("metadata") or {}
        sid = str(meta.get("session_id") or "")
        short = (sid[:8] + "…") if sid else "unknown"
        date = str(meta.get("session_start") or "")[:10] or "unknown"
        # Use the RECORDED source harness; never cfg.host.
        host = str(meta.get("host") or meta.get("source_harness") or "unknown")
        workspace = _workspace_tail(meta.get("workspace_path"))
        project = str(meta.get("project_id") or meta.get("app_id") or "unknown")
        title = _collapse(_reopen_field(m, meta, "title") or "")
        # RF-12: render tags inline on the bullet.
        tag_list = tags_mod.normalize_tags(meta.get("tags"))
        tag_suffix = f" [tags: {' '.join('#' + t for t in tag_list)}]" if tag_list else ""
        qualifier = meta.get("scope_qualifier")
        prefix = f"CONFLICT [{qualifier}]: " if qualifier else ""
        bullet = f"• {prefix}{text}{tag_suffix}"
        if meta.get("origin") == "dream":
            count = int(meta.get("source_memory_count") or 0)
            sessions = int(meta.get("source_session_count") or 0)
            first = str(meta.get("first_seen_at") or "")[:10] or "unknown"
            last = str(meta.get("last_seen_at") or "")[:10] or "unknown"
            header = (
                f"[synthesized_knowledge · {meta.get('dream_kind') or 'unknown'} · "
                f"{count} memories / {sessions} sessions · first {first} · last {last} · "
                f"id={m.get('id')}]"
            )
            new_lines = [header, bullet]
            tentative = "\n".join([RECALL_HEADING, *body_lines, *new_lines])
            if len(tentative) > budget:
                break
            body_lines.extend(new_lines)
            prev_sid = None
            continue
        # RF-15 grouping: consecutive memories from the same session share one
        # header line; the header is emitted only above the first of the run.
        if sid and sid == prev_sid:
            new_lines = [bullet]
        else:
            try:
                encounters = int(meta.get("encounter_count") or 1)
            except (TypeError, ValueError):
                encounters = 1
            encounter_suffix = ""
            if encounters >= 2:
                first = str(meta.get("first_seen_at") or "")[:10] or "unknown"
                last = str(meta.get("last_seen_at") or "")[:10] or "unknown"
                encounter_suffix = f" · seen {encounters}x · first {first} · last {last}"
            header = (f"  [session {short} · {date} · {host} · {workspace} · project {project}"
                      f"{f' · “{title}”' if title else ''}{encounter_suffix}]")
            new_lines = [header, bullet]
        tentative = "\n".join([RECALL_HEADING, *body_lines, *new_lines])
        if full_id is None and sid:
            footer = _recall_footer(
                sid,
                _reopen_field(m, meta, "reopen_command"),
                _reopen_field(m, meta, "archive_path"),
                _reopen_field(m, meta, "reopen_reason"),
                _reopen_field(m, meta, "reopen_kind"),
                host,
            )
        else:
            footer = _recall_footer(full_id, footer_command, footer_archive,
                                    footer_reason, footer_kind, footer_host)
        if len(tentative) + (1 + len(footer) if footer else 0) > budget:
            break
        body_lines.extend(new_lines)
        prev_sid = sid or None
        if full_id is None and sid:
            full_id = sid
            footer_command = _reopen_field(m, meta, "reopen_command")
            footer_archive = _reopen_field(m, meta, "archive_path")
            footer_reason = _reopen_field(m, meta, "reopen_reason")
            footer_kind = _reopen_field(m, meta, "reopen_kind")
            footer_host = host
    if not body_lines:
        return ""
    footer = _recall_footer(full_id, footer_command, footer_archive, footer_reason,
                            footer_kind, footer_host)
    out = "\n".join([RECALL_HEADING, *body_lines])
    return f"{out}\n{footer}" if footer else out


# ----------------------------------------------------------------- Searcher


_CORE_KEYS = {"data", "hash", "created_at", "updated_at", "id", "text_lemmatized",
              "attributed_to"}
_PROMOTED_KEYS = {"user_id", "agent_id", "run_id", "actor_id", "role", "expiration_date"}


class Searcher:
    """Hybrid searcher: one fastembed dense + BM25 encoder, Qdrant REST.

    Encoders load lazily on first use and are kept warm for the process lifetime (the
    warm bridge, step 9, holds one of these and calls :meth:`warm` to pre-load).
    """

    def __init__(self, *, topology: dict, timeout: float = 5.0):
        self.topology = topology
        self.timeout = timeout
        self._dense = None
        self._sparse = None

    def _load_models(self) -> None:
        if self._dense is not None:
            return
        from fastembed import SparseTextEmbedding, TextEmbedding

        self._dense = TextEmbedding(model_name=self.topology["embed_model"])
        self._sparse = SparseTextEmbedding(model_name="Qdrant/bm25")

    def warm(self) -> None:
        """Pre-load the encoders (bridge startup) so the first search is not penalized."""
        self._load_models()

    def _embed_dense(self, text: str) -> list[float]:
        text = text.replace("\n", " ")
        return list(self._dense.embed(text))[0].tolist()

    def _embed_sparse(self, text: str) -> dict:
        enc = list(self._sparse.embed([text.replace("\n", " ")]))[0]
        return {"indices": enc.indices.tolist(), "values": enc.values.tolist()}

    def _rest(self, body: dict, deadline: float) -> list[dict]:
        remaining = max(0.05, deadline - time.monotonic())
        url = f"http://{self.topology['host']}:{self.topology['port']}" \
              f"/collections/{self.topology['collection']}/points/search"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=remaining) as resp:
            return json.loads(resp.read().decode())["result"]

    def _to_memory(self, scored: dict) -> dict:
        payload = scored.get("payload") or {}
        mem: dict[str, Any] = {
            "id": scored["id"],
            "memory": payload.get("data", ""),
            "hash": payload.get("hash"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
            "score": scored["score"],
            "semantic_score": scored.get("semantic", scored["score"]),
        }
        for key in _PROMOTED_KEYS:
            if key in payload:
                mem[key] = payload[key]
        extra = {k: v for k, v in payload.items()
                 if k not in _CORE_KEYS and k not in _PROMOTED_KEYS}
        if extra:
            mem["metadata"] = extra
        return mem

    def search(
        self, query: str, *, filters: dict, limit: int, threshold: float = 0.1,
        exclude_archived: bool = True,
    ) -> list[dict]:
        """Hybrid retrieval mirroring ``Memory._search_vector_store``.

        Returns memory dicts (id/memory/score/metadata/...), already threshold-gated and
        top-k'd by the *hybrid* score. Graceful degrade: any transport error -> [].
        """
        deadline = time.monotonic() + self.timeout
        try:
            self._load_models()
            flt = with_exclusions(
                build_qdrant_filter(filters), exclude_archived=exclude_archived
            )
            internal = max(limit * 4, 60)
            dense_vec = self._embed_dense(query)
            sem = self._rest(
                {"vector": dense_vec, "filter": flt, "limit": internal, "with_payload": True},
                deadline,
            )
            semantic_results = [{"id": str(p["id"]), "score": p["score"],
                                 "payload": p.get("payload")} for p in sem]

            bm25_scores: dict[str, float] = {}
            try:
                sparse_vec = self._embed_sparse(query)
                kw = self._rest(
                    {"vector": {"name": "bm25", "vector": sparse_vec},
                     "filter": flt, "limit": internal, "with_payload": True},
                    deadline,
                )
                mid, steep = get_bm25_params(len(query.split()))
                for p in kw:
                    if p.get("score") and p["score"] > 0:
                        bm25_scores[str(p["id"])] = normalize_bm25(p["score"], mid, steep)
            except Exception:
                bm25_scores = {}  # keyword leg optional

            scored = score_and_rank(semantic_results, bm25_scores=bm25_scores,
                                    threshold=threshold, top_k=limit)
            return [self._to_memory(s) for s in scored]
        except Exception:
            return []

    def search_similar(
        self, text: str, *, filters: dict, limit: int, threshold: float = 0.0,
        exclude_archived: bool = True, exclude_origins: tuple[str, ...] = (),
    ) -> list[dict]:
        """Dense-cosine neighbours of ``text`` (DESIGN §13 dedupe scan).

        Unlike :meth:`search`, the score is the raw **cosine** similarity (no BM25 blend),
        which is what the dedupe threshold is defined against. Returns memory dicts with a
        ``score`` = cosine, threshold-gated at ``threshold``. Graceful degrade -> [].
        """
        deadline = time.monotonic() + self.timeout
        try:
            self._load_models()
            flt = with_exclusions(
                build_qdrant_filter(filters), exclude_archived=exclude_archived,
                exclude_origins=exclude_origins,
            )
            sem = self._rest(
                {"vector": self._embed_dense(text), "filter": flt,
                 "limit": max(limit, 1), "with_payload": True},
                deadline,
            )
            out = []
            for p in sem:
                if p["score"] >= threshold:
                    out.append(self._to_memory({"id": str(p["id"]), "score": p["score"],
                                                "payload": p.get("payload")}))
            return out
        except Exception:
            return []
