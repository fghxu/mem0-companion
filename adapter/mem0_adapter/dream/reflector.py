"""Synthesis and closed-loop procedure helpers."""
from __future__ import annotations


def synthesis_eligible(parents: list[dict], cfg, *, provenance=None) -> bool:
    dream = getattr(cfg, "dream", {}) or {}
    sessions = set()
    for parent in parents:
        payload = parent.get("payload") if isinstance(parent.get("payload"), dict) else parent
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        meta = {**payload, **metadata}
        row = (provenance or {}).get(str(parent.get("id") or parent.get("memory_id") or "")) or {}
        sessions.add(str(row.get("session_id") or meta.get("session_id") or ""))
    sessions.discard("")
    return (
        len(parents) >= int(dream.get("synthesis_min_sources", 3))
        and len(sessions) >= int(dream.get("synthesis_min_sessions", 2))
    )


def target_artifact_id(proposal: dict) -> str:
    return str(proposal.get("update_artifact_id") or proposal.get("target_memory_id") or "")


def procedure_artifact(cfg, proposal: dict) -> str | None:
    verified = proposal.get("how_verified")
    if not verified:
        return None
    lines = [f"# {proposal.get('title') or 'Procedure'}", ""]
    if proposal.get("trigger_symptom"):
        lines.extend([f"Trigger: {proposal['trigger_symptom']}", ""])
    lines.extend(f"{index}. {step}" for index, step in enumerate(proposal.get("steps") or [], 1))
    traps = proposal.get("traps") or []
    if traps:
        lines.extend(["", "Traps:"])
        for trap in traps:
            if isinstance(trap, dict):
                lines.append(f"- {trap.get('approach') or 'Unknown approach'}: {trap.get('why_failed') or 'failed'}")
            else:
                lines.append(f"- {trap}")
    if verified.get("kind") == "transcript":
        lines.extend(["", f"Verified: {verified.get('quote') or verified.get('evidence_quote') or ''}"])
    else:
        lines.extend(["", "Verified: user-asserted verbatim runbook"])
    return "\n".join(lines)


__all__ = ["synthesis_eligible", "target_artifact_id", "procedure_artifact"]
