"""Deterministic Stage 9 validation (DESIGN-DREAM-003 section 9.10).

This module intentionally has no LLM calls.  It accepts both the payload-shaped
records produced by the collector and the small metadata-shaped records used by
older unit tests.
"""
from __future__ import annotations

import json
import re
import uuid

from mem0_adapter import categories, entities

SUCCESS_RE = re.compile(
    r"(exit code 0|exited with code 0|\b0 failed\b|\bpassed\b|\bsucceeded\b|"
    r"\bsuccessfully\b|\bworks now\b|\bthat worked\b|\bfixed it\b|\bresolved\b)", re.I
)
FAILURE_RE = re.compile(
    r"(\bfailed\b(?! 0)|error:|exception|traceback|exit code [1-9]|not found)", re.I
)
_ARTIFACT_ACTIONS = {"INSERT", "CORRECTION", "SYNTHESIS", "PROCEDURE", "CONSOLIDATION"}
_ARCHIVE_ACTIONS = {"QUARANTINE", "SUPERSEDE", "ARCHIVE", "MERGE_ARCHIVE", "DEDUPE"}
_NEW_ARTIFACT_ACTIONS = _ARTIFACT_ACTIONS
_PATCH_ACTIONS = {"VERIFY", "QUARANTINE", "SUPERSEDE", "ARCHIVE", "DEDUPE", "CATEGORY", "SCOPE", "LEDGER_ONLY"}


def _normalized(text: str) -> str:
    return " ".join(str(text or "").split())


def _payload(record: dict | None) -> dict:
    if not record:
        return {}
    payload = record.get("payload")
    if isinstance(payload, dict):
        return payload
    return record


def _meta(record: dict | None) -> dict:
    payload = _payload(record)
    meta = payload.get("metadata")
    merged = {**payload, **meta} if isinstance(meta, dict) else dict(payload)
    provenance = record.get("provenance") if isinstance(record, dict) else None
    if isinstance(provenance, dict):
        merged.update(provenance)
    return merged


def _user_asserted(memory: dict) -> bool:
    meta = _meta(memory)
    return bool(meta.get("verbatim") or meta.get("memory_source") == "memory_add")


def _origin(memory: dict) -> str:
    return str(_meta(memory).get("origin") or "")


def _reject(rule: int, reason: str) -> dict:
    return {"status": "REJECTED", "reject_rule": rule, "reject_reason": reason}


def _valid(result: dict | None = None) -> dict:
    return result or {"status": "VALIDATED", "reject_rule": None, "reject_reason": None}


def _uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _text(record: dict) -> str:
    payload = _payload(record)
    return str(payload.get("data") or payload.get("memory") or payload.get("text") or record.get("memory") or record.get("text") or "")


def _schema_model(action: str):
    from mem0_adapter.dream import models

    return {
        "VERIFY": models.TranscriptVerdict,
        "RECALL_VERIFY": models.RecallVerdict,
        "CONSOLIDATION": models.ConsolidationProposal,
        "SYNTHESIS": models.SynthesisProposal,
        "PROCEDURE": models.ProcedureProposal,
        "CATEGORY": models.CategoryBatch,
        "ORIENTATION": models.OrientationProposal,
    }.get(action)


def _category_list(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value or []]


def _artifact_categories(proposal: dict) -> list[str]:
    """Return the categories that will actually be stored for an artifact."""
    for operation in proposal.get("operations") or []:
        if operation.get("op_type") != "QDRANT_INSERT":
            continue
        payload = operation.get("insert_payload") or {}
        stored = _category_list(payload.get("categories"))
        if stored:
            return stored
    return _category_list(proposal.get("categories"))


def _schema_error(proposal: dict) -> str | None:
    action = str(proposal.get("action_type") or "")
    model = _schema_model(action)
    if model is not None and proposal.get("llm_output") is not None:
        try:
            model.model_validate(proposal["llm_output"])
        except Exception as exc:  # pydantic validation errors are proposal rejections
            return str(exc)
    text = str(proposal.get("text") or "")
    if action in _ARTIFACT_ACTIONS and text and not 15 <= len(text) <= 1600:
        return "artifact-text-bounds"
    stored_categories = _artifact_categories(proposal)
    for value in [*_category_list(proposal.get("categories")), *stored_categories]:
        if value not in categories.SEARCHABLE:
            return "invalid-category"
    if action in _ARTIFACT_ACTIONS:
        target = str(proposal.get("target_memory_id") or "")
        if not target or not _uuid(target):
            return "artifact-id-not-uuid"
        if not proposal.get("text"):
            return "artifact-text-missing"
        if stored_categories[0:1] != ["synthesized_knowledge"]:
            return "artifact-category-missing"
    return None


def _ownership_error(cfg, proposal: dict, points: dict) -> str | None:
    action = str(proposal.get("action_type") or "")
    target = str(proposal.get("target_memory_id") or "")
    if action in _PATCH_ACTIONS and target and target not in points:
        return "missing-target"
    if action == "INDEX_WRITE" and str(target).startswith("wiki:"):
        source_ids = [str(value) for value in proposal.get("source_memory_ids") or []]
        if target != "wiki:index" and not source_ids:
            return "missing-wiki-source"
        if any(value not in points for value in source_ids):
            return "missing-wiki-source"
    if target and target in points:
        if _meta(points[target]).get("user_id") != cfg.user_id:
            return "cross-user-target"
    for parent in proposal.get("parents") or proposal.get("supporting_ids") or []:
        parent = str(parent)
        record = points.get(parent)
        if record is None:
            return "missing-parent"
        if _meta(record).get("user_id") != cfg.user_id:
            return "cross-user-parent"
        if _origin(record) == "dream":
            return "dream-parent"
    return None


def _citation_error(cfg, proposal: dict, points: dict) -> str | None:
    action = str(proposal.get("action_type") or "")
    parents = [str(value) for value in proposal.get("parents") or proposal.get("supporting_ids") or []]
    cluster = {str(value) for value in proposal.get("cluster_members") or []}
    if action == "CONSOLIDATION" and (
        len(parents) < 2 or (cluster and any(value not in cluster for value in parents))
    ):
        return "consolidation-sources"
    if action == "SYNTHESIS":
        dream = getattr(cfg, "dream", {}) or {}
        sessions = {
            str(_meta(points[parent]).get("session_id") or "")
            for parent in parents if parent in points
        }
        sessions.discard("")
        if len(parents) < int(dream.get("synthesis_min_sources", 3)):
            return "synthesis-sources"
        if len(sessions) < int(dream.get("synthesis_min_sessions", 2)):
            return "synthesis-sessions"
    if action == "PROCEDURE":
        verified = proposal.get("how_verified") or {}
        if not verified:
            return "unverified-procedure"
        if verified.get("kind") == "user_asserted":
            memory_id = str(verified.get("memory_id") or "")
            memory = points.get(memory_id)
            if (
                memory is None
                or memory_id not in parents
                or not _user_asserted(memory)
                or _meta(memory).get("memory_source") != "memory_add"
                or _meta(memory).get("verbatim") is not True
            ):
                return "unverified-procedure"
        elif verified.get("kind") == "transcript":
            if str(verified.get("memory_id") or "") not in parents or not verified.get("session_id"):
                return "unverified-procedure"
        else:
            return "unverified-procedure"
    if action == "CORRECTION" and len(parents) != 1:
        return "correction-parent"
    if action == "ORIENTATION":
        required = list(proposal.get("bullets") or [])
        index = proposal.get("index") or {}
        required.extend(index.get("user_profile") or [])
        required.extend(index.get("standing_constraints") or [])
        optional = list(index.get("active_projects") or [])
        for bullet in [*required, *optional]:
            if not isinstance(bullet, dict):
                return "inactive-orientation-citation"
            citations = bullet.get("citations") or []
            if bullet in required and not citations:
                return "inactive-orientation-citation"
            if any(
                str(value) not in points
                or points[str(value)].get("classification") == "unmanaged"
                or _origin(points[str(value)]) == "dream"
                or _payload(points[str(value)]).get("archived") is True
                or _meta(points[str(value)]).get("classification") == "unmanaged"
                or _meta(points[str(value)]).get("user_id") != cfg.user_id
                or _meta(points[str(value)]).get("superseded_by")
                for value in citations
            ):
                return "inactive-orientation-citation"
    return None


def _grounding_error(proposal: dict, slice_text: str, truncated_tool_lines: set[int]) -> str | None:
    action = str(proposal.get("action_type") or "")
    quote = str(proposal.get("evidence_quote") or "")
    verified = proposal.get("how_verified") or {}
    if not quote and isinstance(verified, dict):
        quote = str(verified.get("evidence_quote") or verified.get("quote") or "")
    if proposal.get("evidence_required") and not quote:
        return "evidence-quote-missing"

    # Tool arguments are JSON-encoded in the slice, while the model often quotes the plain text.
    found = quote
    if quote and _normalized(found) not in _normalized(slice_text):
        found = json.dumps(quote, ensure_ascii=False)[1:-1]
        if _normalized(found) not in _normalized(slice_text):
            return "quote-not-in-slice"
    lines = str(slice_text or "").splitlines()
    if quote and action in ("VERIFY", "VERIFIED", "PROCEDURE", "QUARANTINE", "SUPERSEDE", "CORRECTION"):
        for line in truncated_tool_lines:
            if any(
                rendered.startswith(f"[{line}] ") and found in rendered
                for rendered in lines
            ):
                return "truncated-evidence"
        if action == "PROCEDURE" and (not SUCCESS_RE.search(quote) or FAILURE_RE.search(quote)):
            return "invalid-success-quote"
    return None


def _immunity_error(proposal: dict, points: dict) -> str | None:
    action = str(proposal.get("action_type") or "")
    target = str(proposal.get("target_memory_id") or "")
    memory = points.get(target)
    if action in _ARCHIVE_ACTIONS and memory is not None and _user_asserted(memory):
        return "user-asserted"
    fields = proposal.get("fields") or {}
    if memory is not None and _user_asserted(memory) and any(
        key in fields for key in ("text", "data", "memory", "hash")
    ):
        return "user-asserted"
    return None


def _monotonicity_error(proposal: dict, points: dict, encounters=()) -> str | None:
    fields = proposal.get("fields") or {}
    first = fields.get("first_seen_at")
    last = fields.get("last_seen_at")
    if first and last and str(first) > str(last):
        return "encounter-order"
    for key in ("encounter_count", "source_memory_count", "source_session_count"):
        if key in fields:
            try:
                invalid = isinstance(fields[key], bool) or int(fields[key]) < 1
            except (TypeError, ValueError):
                invalid = True
            if invalid:
                return "encounter-count"
    if str(proposal.get("action_type") or "") in _ARTIFACT_ACTIONS:
        from mem0_adapter.dream import encounters as encounter_mod

        parents = [points[str(value)] for value in proposal.get("parents") or []]
        expected = encounter_mod.artifact_aggregate(parents, [
            *encounters,
            *((proposal.get("ledger_after") or {}).get("encounters") or []),
        ])
        for operation in proposal.get("operations") or []:
            if operation.get("op_type") != "QDRANT_INSERT":
                continue
            payload = operation.get("insert_payload") or {}
            for key in ("source_memory_count", "source_session_count", "encounter_count"):
                if payload.get(key) != expected[key]:
                    return "artifact-count-mismatch"
            for key in ("first_seen_at", "last_seen_at"):
                if key in payload and payload.get(key) != expected[key]:
                    return "artifact-count-mismatch"
    return None


def _redaction_error(proposal: dict) -> str | None:
    from mem0_adapter import llm_provider

    values = [proposal.get("text"), proposal.get("evidence_quote")]
    fields = proposal.get("fields") or {}
    values.extend(fields.get(key) for key in ("text", "data", "memory") if fields.get(key))
    for operation in proposal.get("operations") or []:
        payload = operation.get("insert_payload") or {}
        values.extend(payload.get(key) for key in ("text", "data", "memory") if payload.get(key))
        values.extend((operation.get("fields") or {}).get(key) for key in ("text", "data", "memory")
                      if (operation.get("fields") or {}).get(key))
    for value in values:
        if isinstance(value, str) and llm_provider._redact_secrets(value) != value:
            return "secret-detected"
    return None


def _citation_values(item: dict) -> list[str]:
    citations = item.get("citations") or []
    if isinstance(citations, str):
        citations = [citations]
    return [str(value) for value in citations if value]


def _cited_ids(proposal: dict) -> set[str]:
    ids = {
        str(value) for value in proposal.get("parents") or proposal.get("supporting_ids") or []
    }
    ids.update(str(value) for value in proposal.get("source_memory_ids") or [])
    for bullet in proposal.get("bullets") or []:
        if isinstance(bullet, dict):
            ids.update(_citation_values(bullet))
    index = proposal.get("index") or {}
    for section in ("user_profile", "standing_constraints", "active_projects"):
        for item in index.get(section) or []:
            if isinstance(item, dict):
                ids.update(_citation_values(item))
    ids.discard("")
    return ids


def _cas_error(proposal: dict, snapshot: dict, current_points: dict | None) -> str | None:
    # Orient-only deliberately performs no Qdrant read; its Stage 9 contract
    # excludes the CAS rule.  Other file writes still validate every citation.
    if snapshot.get("orient_only"):
        return None
    expected = snapshot.get("tokens") or snapshot.get("cas_tokens") or {}
    action = str(proposal.get("action_type") or "")
    target = str(proposal.get("target_memory_id") or "")
    if target == "orientation":
        # Orientation citations are filtered from the Stage 1 snapshot and
        # re-checked under the write lock immediately before publication.
        return None
    file_target = target.startswith("wiki:")
    ids = _cited_ids(proposal)
    if not file_target:
        ids.add(target)
    ids.discard("")
    if not ids:
        return None
    if action in ("AMBIGUOUS", "RECALL_IGNORED"):
        return None
    if snapshot.get("current_points_unavailable"):
        return "current-points-unavailable"
    current = current_points if current_points is not None else snapshot.get("current_points")
    from mem0_adapter import payload_ops

    for memory_id in ids:
        current_record = (current or {}).get(memory_id)
        is_new_artifact = (
            memory_id == target
            and proposal.get("action_type") in _ARTIFACT_ACTIONS
            and memory_id not in (snapshot.get("points") or {})
            and current_record is None
        )
        if memory_id not in expected:
            if is_new_artifact:
                continue
            return "cas-token-missing"
        payload = _payload((current or {}).get(memory_id)) if current is not None else None
        if payload is None:
            if is_new_artifact:
                continue
            return "cas-missing"
        if payload.get("archived") is True:
            return "cas-archived"
        if payload_ops.token(payload) != expected[memory_id]:
            return "cas-changed"
    return None


def validate_proposal(
    cfg, proposal: dict, *, snapshot: dict, slice_text: str = "",
    truncated_tool_lines: set[int] | None = None, current_points: dict | None = None,
) -> dict:
    """Validate one proposal and return the first failing Stage 9 rule."""
    points = snapshot.get("points") or {}
    action = str(proposal.get("action_type") or "")
    # Dream parents are a derivation-depth violation and must be diagnosed before
    # artifact schema checks, including legacy metadata-shaped test records.
    for parent in proposal.get("parents") or proposal.get("supporting_ids") or []:
        parent_record = points.get(str(parent))
        if parent_record is not None and _origin(parent_record) == "dream":
            return _reject(4, "dream-parent")
    schema_error = _schema_error(proposal)
    if schema_error:
        return _reject(1, schema_error)
    # Keep the legacy archive/missing-target diagnostics stable.
    target = str(proposal.get("target_memory_id") or "")
    memory = points.get(target)
    if action in _ARCHIVE_ACTIONS and (memory is None or _user_asserted(memory)):
        return _reject(6, "user-asserted")
    ownership_error = _ownership_error(cfg, proposal, points)
    if ownership_error:
        return _reject(2, ownership_error)
    citation_error = _citation_error(cfg, proposal, points)
    if citation_error:
        return _reject(3, citation_error)
    grounding_error = _grounding_error(
        proposal, slice_text, truncated_tool_lines or set()
    )
    if grounding_error:
        return _reject(5, grounding_error)
    immunity_error = _immunity_error(proposal, points)
    if immunity_error:
        return _reject(6, immunity_error)
    monotonicity_error = _monotonicity_error(proposal, points, snapshot.get("encounters") or [])
    if monotonicity_error:
        return _reject(8, monotonicity_error)
    redaction_error = _redaction_error(proposal)
    if redaction_error:
        return _reject(9, redaction_error)
    cas_error = _cas_error(proposal, snapshot, current_points)
    if cas_error:
        return {"status": "ABORTED_CAS", "reject_rule": 10, "reject_reason": cas_error}
    return _valid()


def validate_merge(cfg, merge_text: str, sources: list[dict]) -> dict:
    archived = [source for source in sources if not _user_asserted(source)]
    if not archived:
        return _reject(6, "no-archive-eligible-source")
    longest = max(len(_text(source)) for source in archived)
    total = sum(len(_text(source)) for source in archived)
    if len(merge_text) < longest * 0.25 or len(merge_text) > total * 1.30:
        return _reject(7, "compression-ratio")
    required_spans: set[str] = set()
    required_entities: set[str] = set()
    required_negations: set[str] = set()
    for source in archived:
        text = _text(source)
        required_spans.update(re.findall(r"`([^`]+)`", text))
        required_spans.update(re.findall(r"(?<!\w)--?[A-Za-z][\w-]*", text))
        required_entities.update(entities.extract(text))
        required_negations.update(entities.negations(text))
    merged_entities = entities.extract(merge_text)
    merged_negations = entities.negations(merge_text)
    missing_spans = [value for value in required_spans if value not in merge_text]
    if missing_spans or not required_negations <= merged_negations:
        return _reject(6, "missing-entities")
    # Backticked commands and flags are included in entities.extract; all other
    # entities must be retained at 90 percent, as required by DRM-5.3.
    other = required_entities - required_spans
    retained = other & merged_entities
    if other and len(retained) / len(other) < 0.90:
        return _reject(6, "missing-entities")
    return _valid()


def enforce_antiborges(
    cfg, proposals: list[dict], *, active_atomic_chars: int, active_artifact_chars: int,
    wiki_bytes: int = 0, archived_artifact_chars: int = 0,
) -> list[dict]:
    """Reject excess inserts by ascending confidence then proposal_id.

    ``wiki_bytes`` is the existing on-disk wiki size. New wiki proposals are
    included in ``inserts`` so their content is counted exactly once.
    """
    dream = getattr(cfg, "dream", {}) or {}
    ratio = float(dream.get("max_dream_to_atomic_char_ratio", 0.65))
    allowance = 4000
    inserts = sorted(
        [p for p in proposals if p.get("action_type") in _ARTIFACT_ACTIONS
         or (p.get("action_type") == "INDEX_WRITE"
             and (not str(p.get("target_memory_id") or "").startswith("orientation")))],
        key=lambda p: (float(p.get("confidence") or 0), str(p.get("proposal_id") or "")),
    )
    rejected = []
    projected = active_artifact_chars + int(wiki_bytes) - int(archived_artifact_chars)
    for proposal in inserts:
        size = len(str(proposal.get("text") or ""))
        if projected + size > active_atomic_chars * ratio + allowance:
            rejected.append(proposal)
            continue
        projected += size
    return rejected


def projected_antiborges_ratio(
    *, active_atomic_chars: int, active_artifact_chars: int,
    new_artifact_chars: int = 0, archived_artifact_chars: int = 0, wiki_bytes: int = 0,
) -> float:
    if active_atomic_chars <= 0:
        total = active_artifact_chars + new_artifact_chars + wiki_bytes - archived_artifact_chars
        return float("inf") if total > 4000 else 0.0
    return (
        active_artifact_chars + new_artifact_chars - archived_artifact_chars + wiki_bytes
    ) / active_atomic_chars


def _score_only_decay(proposal: dict) -> bool:
    operations = proposal.get("operations") or []
    fields = proposal.get("fields") or {}
    return bool(operations) and set(fields) == {"decay_factor"} and all(
        operation.get("op_type") == "QDRANT_PATCH"
        and set(operation.get("fields") or {}) == {"decay_factor"}
        for operation in operations
    )


_LABEL_FIELDS = {"categories", "category", "epistemic_status", "derivability"}


def _label_only(proposal: dict) -> bool:
    """A non-destructive metadata patch: it relabels a memory and never hides or rewrites it."""
    if proposal.get("action_type") in _ARCHIVE_ACTIONS | _ARTIFACT_ACTIONS:
        return False
    operations = proposal.get("operations") or []
    fields = set(proposal.get("fields") or {})
    return bool(operations) and bool(fields) and fields <= _LABEL_FIELDS and all(
        operation.get("op_type") in ("QDRANT_PATCH", "LEDGER_ONLY")
        and bool(operation.get("fields") or {})
        and set(operation.get("fields") or {}) <= _LABEL_FIELDS
        for operation in operations
    )


def check_blast_radius(cfg, proposals: list[dict], *, active_managed_count: int,
                       total_mutations: int, decay_mutations: int | None = None,
                       label_mutations: int | None = None) -> str | None:
    dream = getattr(cfg, "dream", {}) or {}
    archives = sum(
        1 for proposal in proposals
        if proposal.get("action_type") in ("ARCHIVE", "QUARANTINE", "SUPERSEDE", "DEDUPE")
    )
    if active_managed_count >= 40 and archives > active_managed_count * float(
        dream.get("max_archive_fraction", 0.25)
    ):
        return "CIRCUIT_BREAKER_TRIPPED"
    if decay_mutations is None:
        decay_mutations = sum(
            len(proposal.get("operations") or [])
            for proposal in proposals if _score_only_decay(proposal)
        )
    if label_mutations is None:
        label_mutations = sum(
            len(proposal.get("operations") or [])
            for proposal in proposals if _label_only(proposal)
        )
    destructive_mutations = total_mutations - decay_mutations - label_mutations
    if destructive_mutations > int(dream.get("max_mutations_per_run", 50)):
        return "CIRCUIT_BREAKER_TRIPPED"
    if decay_mutations > int(dream.get("max_decay_mutations_per_run", 500)):
        return "CIRCUIT_BREAKER_TRIPPED"
    if label_mutations > int(dream.get("max_label_mutations_per_run", 200)):
        return "CIRCUIT_BREAKER_TRIPPED"
    return None


def validate_batch(cfg, proposals: list[dict], *, snapshot: dict, slices: dict | None = None,
                   current_points: dict | None = None) -> dict:
    """Validate a batch and apply the two run-level rules."""
    slices = slices or {}
    results = []
    for proposal in proposals:
        key = str(proposal.get("proposal_id") or proposal.get("target_memory_id") or "")
        result = validate_proposal(
            cfg, proposal, snapshot=snapshot,
            slice_text=str((slices.get(key) or {}).get("text") or ""),
            truncated_tool_lines=set((slices.get(key) or {}).get("truncated_tool_lines") or set()),
            current_points=current_points,
        )
        results.append({"proposal": proposal, **result})
    rejected_ids = {
        str(item["proposal"].get("proposal_id") or item["proposal"].get("target_memory_id") or "")
        for item in results if item.get("status") != "VALIDATED"
    }
    active = [
        p for p in proposals
        if str(p.get("proposal_id") or p.get("target_memory_id") or "") not in rejected_ids
    ]
    mutations = sum(
        len(p.get("operations") or []) for p in active
        if p.get("action_type") not in ("MEMO", "INDEX_WRITE")
    )
    decay_mutations = sum(
        len(p.get("operations") or []) for p in active if _score_only_decay(p)
    )
    label_mutations = sum(
        len(p.get("operations") or []) for p in active if _label_only(p)
    )
    if breaker := check_blast_radius(
        cfg, active,
        active_managed_count=int(snapshot.get("active_managed_count") or 0),
        total_mutations=mutations, decay_mutations=decay_mutations,
        label_mutations=label_mutations,
    ):
        for item in results:
            if item.get("status") == "VALIDATED":
                item.update({"status": "REJECTED", "reject_rule": 11, "reject_reason": breaker})
        return {"results": results, "status": breaker, "circuit_breaker": breaker}
    return {"results": results, "status": "VALIDATED", "circuit_breaker": None}


__all__ = [
    "validate_proposal", "validate_batch", "validate_merge", "enforce_antiborges",
    "projected_antiborges_ratio", "check_blast_radius", "SUCCESS_RE", "FAILURE_RE",
]
