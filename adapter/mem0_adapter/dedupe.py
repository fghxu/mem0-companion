"""Dedupe post-pass (DESIGN §13, ADR-007).

Runs in ``capture.py`` step 8 after a successful flush, **only over the memories added by
that flush**. The knob ``cfg.dedupe`` (0..100) selects the band:

  0        no post-pass (dup_rate still reported as 0)
  1..39    guard only (echo rule / injected-span stripping) — nothing runs here
  40..79   scan: mark near-dups in ``dup_marks`` (never delete); recall excludes them
  80..100  scan + merge: survivor (older) updated to a union text, loser deleted +
           tombstoned, event ranges unioned in the registry

The scan uses dense **cosine** similarity (``recall.Searcher.search_similar``), which is
what the threshold is defined against — not the blended hybrid recall score. Threshold
interpolates 0.97 (dedupe=40) → 0.90 (dedupe=79/80) → 0.85 (dedupe=100). At dedupe ≥ 90
the scan widens to user-wide (drops the project filter).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from mem0_adapter import platforms


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] dedupe: {msg}")


def threshold_for(dedupe: int) -> float:
    """Cosine threshold for the band (DESIGN §13)."""
    if dedupe <= 40:
        return 0.97
    if dedupe <= 79:
        return round(0.97 - (dedupe - 40) / 39 * 0.07, 6)
    # 80..100: 0.90 -> 0.85
    return round(0.90 - (dedupe - 80) / 20 * 0.05, 6)


def scan_filters(user_id: str, project_id: str | None, dedupe: int) -> dict:
    """Scan filter: project-scoped below 90, user-wide at >=90 (TC-DDP-07)."""
    f: dict[str, Any] = {"user_id": user_id}
    if dedupe < 90 and project_id:
        f["project_id"] = project_id
    return f


def _created(row: dict | None, fallback: str) -> str:
    return (row or {}).get("created_at") or fallback


def _consolidated(text_a: str, text_b: str) -> str:
    """LLM-free union: longer text wins; note consolidation only if they differ."""
    survivor = text_a if len(text_a) >= len(text_b) else text_b
    other = text_b if survivor is text_a else text_a
    if survivor.strip().lower() == other.strip().lower():
        return survivor
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"{survivor} (consolidated {date})"


def run_post_pass(
    cfg,
    registry,
    *,
    new_memories: list[dict],
    searcher,
    mem,
    user_id: str,
    project_id: str | None,
) -> dict[str, Any]:
    """Run the dedupe post-pass. ``new_memories`` = [{id, text}, ...] from this flush.

    Returns ``{marked, merged, dup_rate, band}``. Never raises (a dedupe failure must not
    fail a capture); on error it logs and reports what it managed.
    """
    added = len(new_memories)
    band = cfg.dedupe
    if band < 40:
        registry.record_dup_rate(added, 0)
        return {"marked": 0, "merged": 0, "dup_rate": 0.0, "band": band}

    thr = threshold_for(band)
    merge = band >= 80
    filters = scan_filters(user_id, project_id, band)

    marked = 0
    merged = 0
    try:
        for item in new_memories:
            mid = item["id"]
            text = item.get("text") or ""
            if not text:
                continue
            row = registry.get_memory(mid)
            if row is None:
                continue
            mid_created = row["created_at"]
            neighbours = searcher.search_similar(text, filters=filters, limit=10,
                                                threshold=thr)
            # Candidates strictly older than this memory (so each pair is marked once,
            # the newer pointing at the older).
            best = None
            for n in neighbours:
                nid = n.get("id")
                if not nid or nid == mid:
                    continue
                if registry.is_dup_marked(nid):
                    continue  # do not chain onto an already-superseded record
                # Age is decided by the registry (provenance source of truth), not the
                # Qdrant payload timestamp.
                n_row = registry.get_memory(nid)
                n_created = n_row["created_at"] if n_row else n.get("created_at")
                if n_created and n_created >= mid_created:
                    continue  # only mark the newer side
                if best is None or n["score"] > best["score"]:
                    best = n
            if best is None:
                continue

            survivor_id = best["id"]
            if not merge:
                registry.mark_dup(mid, dup_of=survivor_id, similarity=best["score"])
                marked += 1
                continue

            # merge: survivor (older) absorbs the newer text; loser deleted + tombstoned.
            survivor_text = best.get("memory") or ""
            merged_text = _consolidated(survivor_text, text)
            from mem0_adapter import locks

            try:
                with locks.qdrant_write_lock(
                    cfg, cfg.reinforce.get("lock_timeout_seconds", 10)
                ):
                    mem.update(survivor_id, text=merged_text)
                    registry.union_event_range(
                        survivor_id, row["event_range_start"], row["event_range_end"]
                    )
                    mem.delete(mid)
            except locks.LockTimeout:
                registry.mark_dup(mid, dup_of=survivor_id, similarity=best["score"])
                marked += 1
                continue
            except Exception as exc:
                _log(f"merge failed for {mid}: {exc}")
                registry.mark_dup(mid, dup_of=survivor_id, similarity=best["score"])
                marked += 1
                continue
            registry.tombstone(mid, reason="dedupe-merge", replaced_by=survivor_id,
                               provenance={"session_id": row["session_id"],
                                           "machine_id": row["machine_id"],
                                           "event_range": [row["event_range_start"],
                                                           row["event_range_end"]]})
            merged += 1
    except Exception as exc:  # never fail a capture for dedupe
        _log(f"post-pass aborted: {exc}")

    dup_rate = ((marked + merged) / added) if added else 0.0
    registry.record_dup_rate(added, marked + merged)
    return {"marked": marked, "merged": merged, "dup_rate": dup_rate, "band": band}
