"""Synthesis and closed-loop procedure helpers."""
from __future__ import annotations


def synthesis_eligible(parents: list[dict], cfg) -> bool:
    dream = getattr(cfg, "dream", {}) or {}
    sessions = {
        str((parent.get("metadata") or {}).get("session_id") or parent.get("session_id") or "")
        for parent in parents
    }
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
    lines.extend(f"{index}. {step}" for index, step in enumerate(proposal.get("steps") or [], 1))
    traps = proposal.get("traps") or []
    if traps:
        lines.extend(["", "Traps:"])
        lines.extend(f"- {trap}" for trap in traps)
    if verified.get("kind") == "transcript":
        lines.extend(["", f"Verified: {verified.get('quote') or ''}"])
    else:
        lines.extend(["", "Verified: user-asserted verbatim runbook"])
    return "\n".join(lines)


__all__ = ["synthesis_eligible", "target_artifact_id", "procedure_artifact"]
