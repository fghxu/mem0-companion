"""Deterministic Stage 9 proposal validation."""
from __future__ import annotations

import re

from mem0_adapter import categories, entities

SUCCESS_RE = re.compile(
    r"(exit code 0|exited with code 0|\b0 failed\b|\bpassed\b|\bsucceeded\b|"
    r"\bsuccessfully\b|\bworks now\b|\bthat worked\b|\bfixed it\b|\bresolved\b)", re.I
)
FAILURE_RE = re.compile(
    r"(\bfailed\b(?! 0)|error:|exception|traceback|exit code [1-9]|not found)", re.I
)


def _normalized(text: str) -> str:
    return " ".join(str(text or "").split())


def _user_asserted(memory: dict) -> bool:
    meta = memory.get("metadata") or {}
    return bool(meta.get("verbatim") or meta.get("memory_source") == "memory_add")


def validate_proposal(cfg, proposal: dict, *, snapshot: dict, slice_text: str = "",
                      truncated_tool_lines: set[int] | None = None) -> dict:
    points = snapshot.get("points") or {}
    target = str(proposal.get("target_memory_id") or "")
    memory = points.get(target)
    if proposal.get("action_type") in ("QUARANTINE", "SUPERSEDE", "ARCHIVE", "MERGE_ARCHIVE"):
        if memory is None or _user_asserted(memory):
            return {"status": "REJECTED", "reject_rule": 6, "reject_reason": "user-asserted"}
    quote = str(proposal.get("evidence_quote") or "")
    if quote and _normalized(quote) not in _normalized(slice_text):
        return {"status": "REJECTED", "reject_rule": 5, "reject_reason": "quote-not-in-slice"}
    if quote and truncated_tool_lines:
        for line in truncated_tool_lines:
            if quote in str(slice_text).splitlines()[line - 1] if line - 1 < len(str(slice_text).splitlines()) else False:
                return {"status": "REJECTED", "reject_rule": 5, "reject_reason": "truncated-evidence"}
    if proposal.get("action_type") == "VERIFY" and quote:
        if not SUCCESS_RE.search(quote) or FAILURE_RE.search(quote):
            return {"status": "REJECTED", "reject_rule": 5, "reject_reason": "invalid-success-quote"}
    for parent in proposal.get("parents") or []:
        parent_memory = points.get(str(parent))
        if parent_memory is None or (parent_memory.get("metadata") or {}).get("origin") == "dream":
            return {"status": "REJECTED", "reject_rule": 4, "reject_reason": "dream-parent"}
    return {"status": "VALIDATED", "reject_rule": None, "reject_reason": None}


def validate_merge(cfg, merge_text: str, sources: list[dict]) -> dict:
    archived = [source for source in sources if not _user_asserted(source)]
    if not archived:
        return {"status": "REJECTED", "reject_rule": 6, "reject_reason": "no-archive-eligible-source"}
    longest = max(len(str(source.get("memory") or source.get("text") or "")) for source in archived)
    total = sum(len(str(source.get("memory") or source.get("text") or "")) for source in archived)
    if len(merge_text) < longest * 0.25 or len(merge_text) > total * 1.30:
        return {"status": "REJECTED", "reject_rule": 7, "reject_reason": "compression-ratio"}
    required = set()
    for source in archived:
        text = str(source.get("memory") or source.get("text") or "")
        required |= entities.extract(text)
        required |= entities.negations(text)
    missing = [value for value in required if value not in entities.extract(merge_text) and value not in entities.negations(merge_text)]
    if missing:
        return {"status": "REJECTED", "reject_rule": 6, "reject_reason": "missing-entities"}
    return {"status": "VALIDATED", "reject_rule": None, "reject_reason": None}


def enforce_antiborges(
    cfg, proposals: list[dict], *, active_atomic_chars: int, active_artifact_chars: int,
    wiki_bytes: int = 0,
) -> list[dict]:
    """Reject excess insert proposals by ascending confidence then proposal_id."""
    dream = getattr(cfg, "dream", {}) or {}
    ratio = float(dream.get("max_dream_to_atomic_char_ratio", 0.65))
    allowance = 4000
    inserts = sorted(
        [proposal for proposal in proposals if proposal.get("action_type") in ("INSERT", "INDEX_WRITE")],
        key=lambda proposal: (float(proposal.get("confidence") or 0), str(proposal.get("proposal_id") or "")),
    )
    rejected = []
    projected = active_artifact_chars + int(wiki_bytes)
    for proposal in inserts:
        projected += len(str(proposal.get("text") or ""))
        if projected > active_atomic_chars * ratio + allowance:
            rejected.append(proposal)
        else:
            projected -= len(str(proposal.get("text") or ""))
    return rejected


def check_blast_radius(cfg, proposals: list[dict], *, active_managed_count: int,
                       total_mutations: int) -> str | None:
    dream = getattr(cfg, "dream", {}) or {}
    archives = sum(1 for proposal in proposals if proposal.get("action_type") in ("ARCHIVE", "QUARANTINE", "SUPERSEDE"))
    if active_managed_count >= 40 and archives > active_managed_count * float(dream.get("max_archive_fraction", 0.25)):
        return "CIRCUIT_BREAKER_TRIPPED"
    if total_mutations > int(dream.get("max_mutations_per_run", 50)):
        return "CIRCUIT_BREAKER_TRIPPED"
    return None


__all__ = ["validate_proposal", "validate_merge", "enforce_antiborges", "check_blast_radius", "SUCCESS_RE", "FAILURE_RE"]
