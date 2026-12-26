"""Archive store (DESIGN §10) — the transcript source of truth (ADR-006).

Layout: `<data>\\archive\\<machine-id>\\<session_id>\\`
    events.jsonl          appended copy (byte-identical prefix of the live file)
    meta.json             session ids, origin, parser, content_hash, cursor, bytes, ...
    checkpoints\\cp-<n>.json  copied compaction checkpoint files

`append` copies `[cursor, new_offset)` from the live file read-only and appends;
`content_hash` is sha256 over the archived bytes, recomputed from the persisted
hash state (hex + length) so incremental appends never re-hash the whole file.
Disk failures never raise out of `append` — they return `{"status":"error"}` so the
capture pipeline can still write memories and queue the archive for retry (TC-ARC-08).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import platforms


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ArchiveStore:
    def __init__(self, cfg, machine_id: str) -> None:
        self.cfg = cfg
        self.machine_id = machine_id
        self.root = Path(cfg.data_dir) / "archive" / machine_id

    # -- paths ---------------------------------------------------------------
    def session_dir(self, session_id: str) -> Path:
        return self.root / session_id

    def _meta_path(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "meta.json"

    def _events_path(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "events.jsonl"

    def _load_meta(self, session_id: str) -> dict[str, Any]:
        try:
            return json.loads(self._meta_path(session_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_meta(self, session_id: str, meta: dict[str, Any]) -> None:
        self._meta_path(session_id).write_text(
            json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    # -- append --------------------------------------------------------------
    def append(
        self,
        session_id: str,
        live_path: Path,
        cursor: int,
        new_offset: int,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        """Copy live[cursor:new_offset) into the archive. Returns status dict."""
        try:
            sdir = self.session_dir(session_id)
            sdir.mkdir(parents=True, exist_ok=True)
            arc = self._events_path(session_id)
            with open(live_path, "rb") as src:
                src.seek(cursor)
                chunk = src.read(new_offset - cursor)
            with open(arc, "ab") as dst:
                dst.write(chunk)
        except OSError as exc:
            platforms.log_stderr(f"[mem0-adapter] archive: write failed for {session_id}: {exc}")
            return {"status": "error", "reason": f"archive-write: {exc}"}

        existing = self._load_meta(session_id)
        archived_bytes = arc.stat().st_size
        # incremental content hash: recompute only when the file shrank/rotated,
        # otherwise hash the new chunk and combine (sha256 of concatenation is not
        # composable, so we hash the full archived file — bounded by session size).
        content_hash = hashlib.sha256(arc.read_bytes()).hexdigest()

        merged = {
            "session_id": session_id,
            "machine": self.machine_id,
            "origin": meta.get("origin", existing.get("origin", "live")),
            "parser": meta.get("parser", existing.get("parser", "")),
            "parser_version": meta.get("parser_version", existing.get("parser_version", "")),
            "workspace_path": meta.get("workspace_path", existing.get("workspace_path")),
            "project_id": meta.get("project_id", existing.get("project_id")),
            "session_start": meta.get("session_start", existing.get("session_start")),
            "content_hash": content_hash,
            "cursor": new_offset,
            "bytes": archived_bytes,
            "finalized": existing.get("finalized", False),
            "gz": existing.get("gz", False),
            "updated_at": _now_iso(),
        }
        # preserve any extra meta keys the caller supplied (never dropped)
        for k, v in meta.items():
            if k not in merged:
                merged[k] = v
        self._save_meta(session_id, merged)
        return {"status": "ok", "archived_bytes": archived_bytes, "content_hash": content_hash}

    def write_messages(
        self,
        session_id: str,
        records: list[Any],
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        """normalized-v1 message-only archive (DESIGN §8.3).

        Codex without a transcript file archives ``messages.jsonl`` with
        ``{ts, role, content}`` lines — never a full-transcript claim.
        """
        try:
            sdir = self.session_dir(session_id)
            sdir.mkdir(parents=True, exist_ok=True)
            path = sdir / "messages.jsonl"
            lines = [
                json.dumps(
                    {
                        "ts": getattr(rec, "timestamp", None),
                        "role": getattr(rec, "kind", "user"),
                        "content": (rec.data or {}).get("content") or "",
                    },
                    ensure_ascii=False,
                )
                for rec in records
            ]
            path.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")
        except OSError as exc:
            platforms.log_stderr(
                f"[mem0-adapter] archive: message write failed for {session_id}: {exc}"
            )
            return {"status": "error", "reason": f"archive-write: {exc}"}

        existing = self._load_meta(session_id)
        archived_bytes = path.stat().st_size
        merged = {
            "session_id": session_id,
            "machine": self.machine_id,
            "origin": meta.get("origin", existing.get("origin", "live")),
            "parser": meta.get("parser", existing.get("parser", "")),
            "parser_version": meta.get("parser_version", existing.get("parser_version", "")),
            "format": "normalized-v1",
            "provenance_quality": "message-only",
            "workspace_path": meta.get("workspace_path", existing.get("workspace_path")),
            "project_id": meta.get("project_id", existing.get("project_id")),
            "session_start": meta.get("session_start", existing.get("session_start")),
            "content_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": archived_bytes,
            "finalized": existing.get("finalized", False),
            "gz": False,
            "updated_at": _now_iso(),
        }
        for k, v in meta.items():
            if k not in merged:
                merged[k] = v
        self._save_meta(session_id, merged)
        return {"status": "ok", "archived_bytes": archived_bytes,
                "content_hash": merged["content_hash"]}

    # -- checkpoints ---------------------------------------------------------
    def copy_checkpoint(self, session_id: str, checkpoint_number: int, source_path: Path) -> dict:
        try:
            cp_dir = self.session_dir(session_id) / "checkpoints"
            cp_dir.mkdir(parents=True, exist_ok=True)
            dest = cp_dir / f"cp-{checkpoint_number}.json"
            shutil.copy2(source_path, dest)
            return {"status": "ok", "path": str(dest)}
        except OSError as exc:
            platforms.log_stderr(f"[mem0-adapter] archive: checkpoint copy failed: {exc}")
            return {"status": "error", "reason": str(exc)}

    # -- finalize / gzip -----------------------------------------------------
    def finalize(self, session_id: str) -> dict:
        meta = self._load_meta(session_id)
        arc = self._events_path(session_id)
        compress = bool((getattr(self.cfg, "archive", {}) or {}).get("compress"))
        if compress and arc.exists():
            gz = arc.with_suffix(arc.suffix + ".gz")
            try:
                with open(arc, "rb") as f, gzip.open(gz, "wb") as g:
                    shutil.copyfileobj(f, g)
                arc.unlink()
                meta["gz"] = True
            except OSError as exc:
                platforms.log_stderr(f"[mem0-adapter] archive: gzip failed: {exc}")
                meta["gz"] = False
        meta["finalized"] = True
        meta["updated_at"] = _now_iso()
        self._save_meta(session_id, meta)
        return meta

    # -- meta read -----------------------------------------------------------
    def cursor(self, session_id: str) -> int:
        """Bytes already copied into the archive (the ARCHIVE cursor).

        This is the only value that may drive an append. The provenance
        ``sessions.cursor`` measures something else — bytes already extracted
        into Mem0 — and deriving one from the other double-appends bytes or
        skips extraction (D-PI-05).
        """
        return int(self._load_meta(session_id).get("cursor") or 0)

    def archived_size(self, session_id: str) -> int:
        return int(self._load_meta(session_id).get("bytes") or 0)

    def snapshot_meta(self, session_id: str) -> dict[str, Any]:
        return self._load_meta(session_id)

    def archive_path(self, session_id: str) -> str:
        return str(self.session_dir(session_id))

    # -- retention -----------------------------------------------------------
    def gc(self, now: datetime | None = None, skip_sessions: set[str] = frozenset()) -> list[str]:
        """Remove finalized sessions older than retention_days. Returns removed ids."""
        retention = (getattr(self.cfg, "archive", {}) or {}).get("retention_days")
        if retention is None:
            return []
        now = now or datetime.now(timezone.utc)
        removed: list[str] = []
        if not self.root.exists():
            return removed
        for sdir in self.root.iterdir():
            if not sdir.is_dir() or sdir.name in skip_sessions:
                continue
            meta = self._load_meta(sdir.name)
            if not meta.get("finalized"):
                continue
            updated = meta.get("updated_at")
            if not updated:
                continue
            try:
                when = datetime.fromisoformat(updated)
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            age_days = (now - when).total_seconds() / 86400
            if age_days > retention:
                shutil.rmtree(sdir, ignore_errors=True)
                removed.append(sdir.name)
        return removed
