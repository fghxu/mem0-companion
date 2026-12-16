"""Cross-harness federation (HP-2) — read across sibling ``*-plugin`` data dirs.

Each harness installs into its own data dir (``vscode-copilot-plugin``,
``claude-code-plugin``, ``codex-plugin``, ...) under a shared parent, and each
holds its own ``provenance.db`` / ``archive-index.db`` with a distinct
``machine_id``. A tool run in one harness must still *see* (and reopen)
sessions captured by the others, while every write stays in the primary dir.

``FederatedRegistry`` / ``FederatedArchiveIndex`` are thin routing wrappers:
they expose the same call shapes as ``provenance.Registry`` and
``archive_index.ArchiveIndex`` so ``conversation_mcp`` can use them unchanged.
Discovery is strictly inspect-only — it never creates files or DBs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mem0_adapter import platforms

# Sibling data dirs are the ``*-plugin`` children of the primary's parent that
# already contain one of our DB files.
_SIBLING_SUFFIX = "-plugin"
_DB_FILES = ("provenance.db", "archive-index.db")


def discover_sibling_data_dirs(primary: Path) -> list[Path]:
    """Sorted resolved sibling data dirs; primary and DB-less dirs excluded."""
    primary = Path(primary).resolve()
    parent = primary.parent
    out: list[Path] = []
    try:
        children = sorted(parent.iterdir())
    except OSError:
        return []
    for child in children:
        try:
            if not child.is_dir() or not child.name.endswith(_SIBLING_SUFFIX):
                continue
            resolved = child.resolve()
            if resolved == primary:
                continue
            if any((child / name).exists() for name in _DB_FILES):
                out.append(resolved)
        except OSError:
            continue
    return out


class FederatedRegistry:
    """Registry facade: writes -> primary; reads -> primary then siblings.

    Session lookups fall back to a ``session_id``-only match across all
    registries so a caller holding the primary ``machine_id`` can still resolve
    a sibling row (the sibling rows carry their own ``machine_id``).
    """

    def __init__(self, primary, siblings: list | None = None) -> None:
        self.primary = primary
        self.siblings = list(siblings or [])
        self.all = [primary, *self.siblings]

    # -- writes (primary only) ------------------------------------------------
    def upsert_session(self, machine: str, session_id: str, meta: dict) -> dict:
        return self.primary.upsert_session(machine, session_id, meta)

    def advance_cursor(self, machine: str, session_id: str, **kw) -> None:
        self.primary.advance_cursor(machine, session_id, **kw)

    def set_archive_path(self, machine: str, session_id: str, archive_path: str) -> None:
        self.primary.set_archive_path(machine, session_id, archive_path)

    def set_status(self, machine: str, session_id: str, status: str) -> None:
        self.primary.set_status(machine, session_id, status)

    def link_memory(self, memory_id: str, machine: str, session_id: str, **kw) -> None:
        self.primary.link_memory(memory_id, machine, session_id, **kw)

    def update_memory_tags(self, memory_id: str, tags: list[str]) -> None:
        self.primary.update_memory_tags(memory_id, tags)

    def union_event_range(self, memory_id: str, start, end) -> None:
        self.primary.union_event_range(memory_id, start, end)

    def set_sync_state(self, memory_id: str, state: str) -> None:
        self.primary.set_sync_state(memory_id, state)

    def mark_dup(self, memory_id: str, **kw) -> None:
        self.primary.mark_dup(memory_id, **kw)

    def tombstone(self, memory_id: str, **kw) -> None:
        self.primary.tombstone(memory_id, **kw)

    def record_dup_rate(self, added: int, marked_or_merged: int) -> None:
        self.primary.record_dup_rate(added, marked_or_merged)

    def log(self, kind: str, detail: str = "") -> None:
        self.primary.log(kind, detail)

    def pending_sync(self) -> list[dict]:
        return self.primary.pending_sync()

    def last_dup_rate(self) -> float | None:
        return self.primary.last_dup_rate()

    # -- reads (primary first, then siblings) ---------------------------------
    def get_session(self, machine: str, session_id: str) -> dict | None:
        for reg in self.all:
            row = reg.get_session(machine, session_id)
            if row:
                return row
        # machine mismatch (a sibling captured the session under its own
        # machine_id): resolve by session_id alone, newest first.
        for reg in self.all:
            try:
                cur = reg.con.execute(
                    "SELECT * FROM sessions WHERE session_id=? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (session_id,),
                )
                row = cur.fetchone()
            except Exception:  # noqa: BLE001 - a broken sibling must not break reads
                row = None
            if row:
                return dict(row)
        return None

    def list_sessions(self, machine: str | None = None, origin: str | None = None,
                      limit: int | None = None) -> list[dict]:
        merged: dict[tuple, dict] = {}
        for reg in self.all:
            for row in reg.list_sessions(machine=machine, origin=origin):
                merged.setdefault((row.get("machine_id"), row.get("session_id")), row)
        rows = sorted(merged.values(), key=lambda r: (r.get("session_start") or "",
                                                      r.get("session_id") or ""))
        return rows[:limit] if limit else rows

    def get_memory(self, memory_id: str) -> dict | None:
        for reg in self.all:
            row = reg.get_memory(memory_id)
            if row:
                return row
        return None

    def memories_for_session(self, machine: str, session_id: str) -> list[dict]:
        for reg in self.all:
            rows = reg.memories_for_session(machine, session_id)
            if rows:
                return rows
        # machine mismatch: try by session_id alone across all registries.
        for reg in self.all:
            try:
                cur = reg.con.execute(
                    "SELECT m.* FROM memories m "
                    "LEFT JOIN tombstones t ON t.memory_id=m.memory_id "
                    "WHERE m.session_id=? AND m.sync_state!='tombstoned' "
                    "AND t.memory_id IS NULL ORDER BY m.event_range_start",
                    (session_id,),
                )
                rows = [reg._parse_tags(dict(r)) for r in cur.fetchall()]
            except Exception:  # noqa: BLE001
                rows = []
            if rows:
                return rows
        return []

    def session_for_memory(self, memory_id: str) -> dict | None:
        for reg in self.all:
            row = reg.session_for_memory(memory_id)
            if row:
                return row
        return None

    def get_tombstone(self, memory_id: str) -> dict | None:
        for reg in self.all:
            row = reg.get_tombstone(memory_id)
            if row:
                return row
        return None

    def is_dup_marked(self, memory_id: str) -> bool:
        return any(reg.is_dup_marked(memory_id) for reg in self.all)

    def dup_marked_ids(self) -> set[str]:
        out: set[str] = set()
        for reg in self.all:
            try:
                out |= reg.dup_marked_ids()
            except Exception:  # noqa: BLE001
                continue
        return out

    def close(self) -> None:
        for reg in self.all:
            try:
                reg.close()
            except Exception:  # noqa: BLE001 - best-effort close
                continue


class FederatedArchiveIndex:
    """ArchiveIndex facade: writes -> primary; search -> all, deduped, limited."""

    def __init__(self, primary, siblings: list | None = None) -> None:
        self.primary = primary
        self.siblings = list(siblings or [])
        self.all = [primary, *self.siblings]

    def upsert(self, **kw) -> None:
        self.primary.upsert(**kw)

    def remove(self, *, session_id: str, machine: str) -> None:
        self.primary.remove(session_id=session_id, machine=machine)

    def count(self) -> int:
        return self.primary.count()

    def search(self, query: str, *, machine: str | None = None,
               project: str | None = None, date_from: str | None = None,
               date_to: str | None = None, limit: int = 10) -> list[dict]:
        merged: list[dict] = []
        seen: set[tuple] = set()
        for idx in self.all:
            try:
                rows = idx.search(query, machine=machine, project=project,
                                  date_from=date_from, date_to=date_to,
                                  limit=max(1, int(limit)))
            except Exception:  # noqa: BLE001 - a broken sibling must not break search
                continue
            for row in rows:
                key = (row.get("machine"), row.get("session_id"))
                if key in seen:
                    continue
                seen.add(key)
                merged.append(row)
        return merged[:max(1, int(limit))]

    def close(self) -> None:
        for idx in self.all:
            try:
                idx.close()
            except Exception:  # noqa: BLE001
                continue


def open_federated_registry(cfg, *, machine_id: str | None = None):
    """Open the primary registry plus any sibling registries (HP-2).

    Returns a ``FederatedRegistry``; on any failure opening a sibling, that
    sibling is skipped (federation is best-effort, never fatal).
    """
    from mem0_adapter import archive_index as ai
    from mem0_adapter.provenance import open_registry

    primary = open_registry(cfg, machine_id=machine_id)
    siblings: list = []
    try:
        primary_dir = Path(cfg.data_dir)
    except (AttributeError, TypeError):
        return FederatedRegistry(primary, [])
    for sib_dir in discover_sibling_data_dirs(primary_dir):
        try:
            if (sib_dir / "provenance.db").is_file():
                siblings.append(_open_sibling_registry(sib_dir))
        except Exception as exc:  # noqa: BLE001
            platforms.log_stderr(
                f"[mem0-adapter] federation: skipping sibling {sib_dir}: {exc}")
    return FederatedRegistry(primary, siblings)


def open_federated_archive_index(cfg, *, registry=None):
    """Open the primary archive index plus sibling indexes (best-effort)."""
    from mem0_adapter import archive_index as ai

    primary = ai.ArchiveIndex(ai.index_path(cfg), registry=registry)
    siblings: list = []
    try:
        primary_dir = Path(cfg.data_dir)
    except (AttributeError, TypeError):
        return FederatedArchiveIndex(primary, [])
    for sib_dir in discover_sibling_data_dirs(primary_dir):
        try:
            if (sib_dir / "archive-index.db").is_file():
                siblings.append(ai.ArchiveIndex(sib_dir / "archive-index.db"))
        except Exception as exc:  # noqa: BLE001
            platforms.log_stderr(
                f"[mem0-adapter] federation: skipping sibling index {sib_dir}: {exc}")
    return FederatedArchiveIndex(primary, siblings)


def _open_sibling_registry(sib_dir: Path):
    from mem0_adapter.provenance import Registry

    return Registry(sib_dir / "provenance.db")


__all__ = [
    "FederatedArchiveIndex",
    "FederatedRegistry",
    "discover_sibling_data_dirs",
    "open_federated_archive_index",
    "open_federated_registry",
]
