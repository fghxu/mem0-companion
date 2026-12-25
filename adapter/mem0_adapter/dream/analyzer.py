"""Deterministic Dream analysis and verdict-to-proposal mapping."""
from __future__ import annotations

import uuid

from mem0_adapter import entities

from mem0_adapter.dream import DREAM_NAMESPACE


def verdict_to_proposals(
    verdict: str, memory: dict, *, evidence_quote: str = "", cfg,
    slice_text: str = "", corrected_text: str | None = None,
) -> list[dict]:
    memory_id = str(memory.get("id") or memory.get("memory_id") or "")
    if not memory_id:
        return []
    if verdict == "VERIFIED":
        return [{"proposal_id": str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "verified")),
                 "action_type": "VERIFY", "target_memory_id": memory_id,
                 "fields": {"epistemic_status": "transcript_verified"}}]
    if verdict == "UNVERIFIABLE":
        return [{"proposal_id": str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "unverifiable")),
                 "action_type": "LEDGER_ONLY", "target_memory_id": memory_id,
                 "fields": {"epistemic_status": "unverifiable"}}]
    if verdict == "CONTRADICTED_NO_FIX":
        return [{"proposal_id": str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "quarantine")),
                 "action_type": "QUARANTINE", "target_memory_id": memory_id,
                 "fields": {"archived": True, "dream_state": "quarantined",
                            "epistemic_status": "quarantined"}}]
    if verdict == "CONTRADICTED_CORRECTABLE":
        correction_id = str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "correction"))
        return [
            {"proposal_id": str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "correction")),
             "action_type": "CORRECTION", "target_memory_id": correction_id,
             "parents": [memory_id], "text": corrected_text or "Corrected statement.",
             "fields": {"origin": "dream", "dream_kind": "correction"}},
            {"proposal_id": str(uuid.uuid5(DREAM_NAMESPACE, memory_id + "supersede")),
             "action_type": "SUPERSEDE", "target_memory_id": memory_id,
             "fields": {"archived": True, "dream_state": "superseded",
                        "superseded_by": correction_id}},
        ]
    return []


def deterministic_findings(memories: list[dict]) -> list[dict]:
    """Return deterministic duplicate/conflict/ambiguity findings for a cluster."""
    findings = []
    for index, left in enumerate(memories):
        left_text = str(left.get("memory") or left.get("text") or "")
        if len(left_text) < 25 or (left_text.lower().startswith(("it ", "this ", "that ", "the issue", "yesterday", "today")) and not entities.extract(left_text)):
            findings.append({"kind": "AMBIGUOUS", "memory_id": left.get("id")})
        for right in memories[index + 1:]:
            right_text = str(right.get("memory") or right.get("text") or "")
            if entities.conflicts(left_text, right_text):
                findings.append({"kind": "CONTRADICTION_ERROR", "memory_ids": [left.get("id"), right.get("id")]})
    return findings


__all__ = ["verdict_to_proposals", "deterministic_findings"]
