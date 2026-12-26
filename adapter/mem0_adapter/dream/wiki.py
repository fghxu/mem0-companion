"""Phase 2 user-scoped wiki pages, redirects and link validation."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from mem0_adapter import orientation

_LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_CITATION_RE = re.compile(r"\[mem:[0-9a-fA-F]{8}\]")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _root(cfg, root: Path | None) -> Path:
    return Path(root) if root is not None else Path(cfg.shared_dir) / "dream" / "wiki" / orientation.safe_user_id(cfg.user_id)


def _front_matter(page: dict, cfg, run_id: str) -> str:
    source_ids = [str(value) for value in page.get("source_memory_ids") or []]
    values = {
        "slug": str(page["slug"]), "title": str(page.get("title") or page["slug"]),
        "user_id": cfg.user_id, "updated_at": page.get("updated_at") or _now_iso(),
        "dream_run_id": run_id, "source_memory_ids": source_ids,
        "source_session_count": int(page.get("source_session_count") or 1),
        "first_seen_at": page.get("first_seen_at") or "",
        "last_seen_at": page.get("last_seen_at") or "",
    }
    return "---\n" + "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in values.items()) + "\n---\n"


def _citation(memory_id: str) -> str:
    return f"[mem:{hashlib.sha256(str(memory_id).encode()).hexdigest()[:8]}]"


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value).strip().lower()).strip(".-")
    if not slug or not _SLUG_RE.match(slug):
        raise ValueError(f"invalid wiki slug: {value!r}")
    return slug


def citation_for(memory_id: str) -> str:
    """Return the stable eight-hex citation used by wiki claims."""
    return _citation(memory_id)


def citation_memory_id(citation: str, source_memory_ids=()) -> str | None:
    match = _CITATION_RE.fullmatch(str(citation or ""))
    if not match:
        return None
    return next((str(value) for value in source_memory_ids if _citation(value) == match.group(0)), None)


def validate_citations(page: dict, source_memory_ids: list[str]) -> list[str]:
    """Return claim lines with missing or unknown memory citations."""
    source_ids = [str(value) for value in source_memory_ids]
    text = "\n".join(str(line) for line in page.get("lines") or [])
    claims = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    invalid = []
    for line in claims:
        citations = _CITATION_RE.findall(line)
        if not citations or any(citation_memory_id(value, source_ids) is None for value in citations):
            invalid.append(line)
    return invalid


def _page_groups(cfg, points: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for point in points:
        payload = point.get("payload") or point
        metadata = payload.get("metadata") or payload
        if payload.get("user_id") != cfg.user_id or payload.get("archived") is True:
            continue
        origin = payload.get("origin")
        epistemic = payload.get("epistemic_status")
        if origin != "dream" and epistemic not in ("transcript_verified", "user_asserted"):
            continue
        tags = metadata.get("tags") or payload.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        for tag in tags or ["general"]:
            slug = _safe_slug(str(tag).lstrip("#"))
            groups.setdefault(slug, []).append({"id": str(point.get("id")), "payload": payload})
    return groups


def plan_pages(cfg, points: list[dict], *, run_id: str, root: Path | None = None) -> list[dict]:
    """Build bounded wiki pages without writing files or ledger rows."""
    if not (getattr(cfg, "dream", {}) or {}).get("wiki_enabled", False):
        return []
    base = _root(cfg, root)
    limit = int((getattr(cfg, "dream", {}) or {}).get("wiki_max_lines_per_page", 600))
    planned = []
    for slug, members in sorted(_page_groups(cfg, points).items()):
        if len(members) < 3:
            continue
        lines = [f"# {slug}", ""]
        for member in members:
            payload = member["payload"]
            text = str(payload.get("data") or payload.get("memory") or payload.get("text") or "")
            lines.append(f"- {text} {_citation(member['id'])}")
        page = {
            "slug": slug, "title": slug, "lines": lines,
            "source_memory_ids": [member["id"] for member in members],
            "source_session_count": len({str((member["payload"].get("metadata") or member["payload"]).get("session_id") or "") for member in members}),
            "first_seen_at": min((member["payload"].get("first_seen_at") or "" for member in members), default=""),
            "last_seen_at": max((member["payload"].get("last_seen_at") or "" for member in members), default=""),
        }
        invalid = validate_citations(page, page["source_memory_ids"])
        if invalid:
            raise ValueError(f"wiki page {slug} has uncited or unknown claims")
        chunks = chunks_for_page(page, lines, cfg, run_id, limit)
        for index, chunk in enumerate(chunks):
            name = slug if index == 0 else f"{slug}-{index + 1}"
            page_slug = {**page, "slug": name}
            front_matter = _front_matter(page_slug, cfg, run_id).splitlines()
            content = "\n".join(front_matter + chunk) + "\n"
            planned.append({
                **page_slug, "path": base / f"{name}.md", "content": content,
                "lines": chunk, "source_memory_ids": page["source_memory_ids"],
            })
    return planned


def compile_pages(cfg, points: list[dict], *, run_id: str, root: Path | None = None) -> list[Path]:
    """Compile active artifacts and verified atomic memories into topic pages."""
    planned = plan_pages(cfg, points, run_id=run_id, root=root)
    if not planned:
        return []
    pages = [{
        "content": page["content"],
        "slug": page["slug"], "title": page.get("title") or page["slug"],
        "lines": page.get("lines") or [], "source_memory_ids": page.get("source_memory_ids") or [],
        "source_session_count": page.get("source_session_count") or 1,
        "first_seen_at": page.get("first_seen_at") or "", "last_seen_at": page.get("last_seen_at") or "",
    } for page in planned]
    return publish_pages(cfg, pages, run_id=run_id, root=root)


def write_pages(cfg, pages: list[dict], *, root: Path | None = None, run_id: str | None = None) -> list[Path]:
    """Write legacy raw-Markdown pages.

    Stage 7C uses :func:`publish_pages`; this helper remains compatible with the
    original Phase 2 tests and callers that already supply complete Markdown.
    """
    if not (getattr(cfg, "dream", {}) or {}).get("wiki_enabled", False):
        return []
    base = _root(cfg, root)
    base.mkdir(parents=True, exist_ok=True)
    limit = int((getattr(cfg, "dream", {}) or {}).get("wiki_max_lines_per_page", 600))
    written = []
    for page in pages:
        slug = _safe_slug(str(page["slug"]))
        lines = list(page.get("lines") or [])
        chunks = [lines[index:index + limit] for index in range(0, len(lines), limit)] or [[]]
        for index, chunk in enumerate(chunks):
            name = slug if index == 0 else f"{slug}-{index + 1}"
            path = base / f"{name}.md"
            temporary = path.with_suffix(".tmp")
            temporary.write_text("\n".join(chunk) + ("\n" if chunk else ""), encoding="utf-8")
            temporary.replace(path)
            written.append(path)
    index = base / "index.md"
    slugs = sorted({path.stem for path in base.glob("*.md") if path.stem != "index"})
    index.write_text("\n".join(f"- [[{slug}]]" for slug in slugs) + "\n", encoding="utf-8")
    return written


def publish_pages(cfg, pages: list[dict], *, root: Path | None = None, run_id: str = "manual") -> list[Path]:
    """Publish Stage 7C pages with the DRM-12.2 front matter."""
    if not (getattr(cfg, "dream", {}) or {}).get("wiki_enabled", False):
        return []
    base = _root(cfg, root)
    base.mkdir(parents=True, exist_ok=True)
    limit = int((getattr(cfg, "dream", {}) or {}).get("wiki_max_lines_per_page", 600))
    written = []
    for page in pages:
        slug = _safe_slug(str(page["slug"]))
        if page.get("content") is not None:
            content = str(page["content"])
            content_lines = content.splitlines()
            if not content.startswith("---\n") or "---" not in content_lines[1:]:
                raise ValueError(f"wiki page {slug} is missing required front matter")
            lines = content_lines[content_lines.index("---", 1) + 1:]
            page = {**page, "lines": lines}
        else:
            lines = list(page.get("lines") or [])
        invalid = validate_citations(page, [str(value) for value in page.get("source_memory_ids") or []])
        if invalid:
            raise ValueError(f"wiki page {slug} has uncited or unknown claims")
        if page.get("content") is not None:
            path = base / f"{slug}.md"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(str(page["content"]), encoding="utf-8")
            temporary.replace(path)
            written.append(path)
            _track_page(cfg, base, slug, path, page, run_id)
            continue
        chunks: list[tuple[str, list[str]]] = []
        for index, chunk in enumerate(chunks_for_page(page, lines, cfg, run_id, limit)):
            name = slug if index == 0 else f"{slug}-{index + 1}"
            chunks.append((name, chunk))
        for name, chunk in chunks:
            path = base / f"{name}.md"
            front_matter = _front_matter({**page, "slug": name}, cfg, run_id).splitlines()
            if len(front_matter) + len(chunk) > limit:
                raise ValueError("wiki_max_lines_per_page is too small for required front matter")
            temporary = path.with_suffix(".tmp")
            temporary.write_text("\n".join(front_matter + chunk) + "\n", encoding="utf-8")
            temporary.replace(path)
            written.append(path)
            _track_page(cfg, base, name, path, {**page, "slug": name}, run_id)
    index = base / "index.md"
    slugs = sorted({path.stem for path in base.glob("*.md") if path.stem != "index"})
    index.write_text("\n".join(f"- [[{slug}]]" for slug in slugs) + "\n", encoding="utf-8")
    return written


def chunks_for_page(page: dict, lines: list[str], cfg, run_id: str, limit: int) -> list[list[str]]:
    front_matter = _front_matter(page, cfg, run_id).splitlines()
    if len(front_matter) + 1 > limit:
        raise ValueError("wiki_max_lines_per_page is too small for required front matter")
    content_limit = limit - len(front_matter)
    return [lines[index:index + content_limit] for index in range(0, len(lines), content_limit)] or [[]]


def _track_page(cfg, base: Path, slug: str, path: Path, page: dict, run_id: str) -> None:
    from mem0_adapter import ledger as ledger_mod

    led = ledger_mod.open_ledger(cfg)
    try:
        text = path.read_text(encoding="utf-8")
        led.con.execute(
            "INSERT INTO dream_topic_pages(user_id,slug,title,file_path,status,redirect_to_slug,line_count,byte_count,"
            "source_memory_ids_json,content_hash,last_dream_run_id,updated_at) VALUES(?,?,?,?, 'active',NULL,?,?,?,?,?,?) "
            "ON CONFLICT(user_id,slug) DO UPDATE SET title=excluded.title,file_path=excluded.file_path,status='active',"
            "redirect_to_slug=NULL,line_count=excluded.line_count,byte_count=excluded.byte_count,"
            "source_memory_ids_json=excluded.source_memory_ids_json,content_hash=excluded.content_hash,"
            "last_dream_run_id=excluded.last_dream_run_id,updated_at=excluded.updated_at",
            (
                cfg.user_id, slug, page.get("title") or slug, str(path), len(text.splitlines()),
                len(text.encode("utf-8")), json.dumps(page.get("source_memory_ids") or []),
                hashlib.sha256(text.encode()).hexdigest(), run_id, _now_iso(),
            ),
        )
        led.con.commit()
    finally:
        led.close()


def rename_page(cfg, old_slug: str, new_slug: str, *, root: Path | None = None) -> Path:
    base = _root(cfg, root)
    old_slug, new_slug = _safe_slug(old_slug), _safe_slug(new_slug)
    if old_slug == new_slug:
        raise ValueError("old and new wiki slugs must differ")
    if not (base / f"{new_slug}.md").is_file():
        raise ValueError(f"target wiki page does not exist: {new_slug}")
    stub = base / f"{old_slug}.md"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(f"MOVED TO [[{new_slug}]]\n", encoding="utf-8")
    from mem0_adapter import ledger as ledger_mod

    led = ledger_mod.open_ledger(cfg)
    try:
        text = stub.read_text(encoding="utf-8")
        led.con.execute(
            "INSERT INTO dream_topic_pages(user_id,slug,title,file_path,status,redirect_to_slug,line_count,byte_count,"
            "source_memory_ids_json,content_hash,last_dream_run_id,updated_at) VALUES(?,?,?,?, 'redirected',?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id,slug) DO UPDATE SET title=excluded.title,file_path=excluded.file_path,status='redirected',"
            "redirect_to_slug=excluded.redirect_to_slug,line_count=excluded.line_count,byte_count=excluded.byte_count,"
            "source_memory_ids_json=excluded.source_memory_ids_json,content_hash=excluded.content_hash,"
            "last_dream_run_id=excluded.last_dream_run_id,updated_at=excluded.updated_at",
            (cfg.user_id, old_slug, old_slug, str(stub), new_slug, len(text.splitlines()),
             len(text.encode("utf-8")), "[]", hashlib.sha256(text.encode()).hexdigest(), "manual", _now_iso()),
        )
        led.con.commit()
    finally:
        led.close()
    return stub


def _redirect_target(base: Path, slug: str) -> str | None:
    seen = set()
    while slug not in seen:
        seen.add(slug)
        path = base / f"{slug}.md"
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8").strip()
        match = _LINK_RE.fullmatch(text.replace("MOVED TO ", ""))
        if not match:
            return slug
        slug = _safe_slug(match.group(1))
    return None


def validate_links(cfg, *, root: Path | None = None, pages: list[dict] | None = None) -> dict:
    """Validate links against existing pages plus the proposed publication set."""
    base = _root(cfg, root)
    proposed = {
        _safe_slug(str(page["slug"])): str(page.get("content") or "\n".join(page.get("lines") or []))
        for page in pages or []
    }
    available = {
        path.stem: path.read_text(encoding="utf-8")
        for path in base.glob("*.md") if path.is_file()
    } if base.is_dir() else {}
    available.update(proposed)

    def target(slug: str) -> str | None:
        seen = set()
        while slug not in seen:
            seen.add(slug)
            text = available.get(slug)
            if text is None:
                return None
            match = _LINK_RE.fullmatch(text.strip().replace("MOVED TO ", ""))
            if not match:
                return slug
            slug = _safe_slug(match.group(1))
        return None

    broken = []
    for slug, text in available.items():
        for linked in _LINK_RE.findall(text):
            try:
                linked_slug = _safe_slug(linked)
            except ValueError:
                broken.append(linked)
                continue
            if target(linked_slug) is None:
                broken.append(linked)
    return {"status": "REJECTED" if broken else "VALIDATED", "broken": sorted(set(broken))}


def read_page(cfg, slug: str, *, root: Path | None = None) -> str:
    base = _root(cfg, root)
    slug = _safe_slug(slug)
    target = _redirect_target(base, slug)
    if target is None:
        return ""
    return (base / f"{target}.md").read_text(encoding="utf-8").strip()


def list_pages(cfg, *, root: Path | None = None) -> list[str]:
    base = _root(cfg, root)
    return sorted(
        path.stem for path in base.glob("*.md")
        if path.stem != "index" and _redirect_target(base, path.stem) is not None
    )


def topic_slugs(cfg) -> list[str]:
    return list_pages(cfg)


def _front_matter_value(text: str, key: str):
    prefix = f"{key}:"
    for line in text.splitlines():
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):].strip())
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
    return None


def _topic_page(page: dict, slug: str, path: Path, content: str, run_id: str,
                *, status: str = "active", redirect_to_slug: str | None = None) -> dict:
    return {
        "slug": slug, "title": page.get("title") or slug,
        "path": str(path), "file_path": str(path), "content": content,
        "status": status, "redirect_to_slug": redirect_to_slug,
        "source_memory_ids": [str(value) for value in page.get("source_memory_ids") or []],
        "source_session_count": page.get("source_session_count") or 1,
        "first_seen_at": page.get("first_seen_at") or "",
        "last_seen_at": page.get("last_seen_at") or "",
        "dream_run_id": run_id,
    }


def page_operations(cfg, pages: list[dict], *, run_id: str,
                    redirects: dict[str, str] | None = None) -> list[dict]:
    """Build journalable page, redirect and index writes with complete metadata."""
    base = _root(cfg, None)
    planned = []
    for page in pages:
        slug = _safe_slug(str(page["slug"]))
        path = Path(page.get("path") or base / f"{slug}.md")
        content = str(page.get("content") or "")
        if not content:
            content = _front_matter({**page, "slug": slug}, cfg, run_id) + "\n".join(
                str(line) for line in page.get("lines") or []
            ) + "\n"
        planned.append({**page, "slug": slug, "path": path, "content": content})

    redirect_targets = {
        _safe_slug(str(old)): _safe_slug(str(new))
        for old, new in (redirects or {}).items()
    }
    for page in planned:
        for key in ("redirect_from", "previous_slug", "split_from"):
            if page.get(key):
                redirect_targets.setdefault(_safe_slug(str(page[key])), page["slug"])

    planned_by_slug = {page["slug"]: page for page in planned}
    if base.is_dir():
        for path in base.glob("*.md"):
            if path.stem == "index" or path.stem in planned_by_slug or path.stem in redirect_targets:
                continue
            text = path.read_text(encoding="utf-8")
            if text.strip().startswith("MOVED TO"):
                continue
            old_sources = set(_front_matter_value(text, "source_memory_ids") or [])
            if not old_sources:
                continue
            candidates = [
                page for page in planned
                if old_sources & {str(value) for value in page.get("source_memory_ids") or []}
            ]
            if candidates:
                best = max(candidates, key=lambda page: len(old_sources & {
                    str(value) for value in page.get("source_memory_ids") or []
                }))
                redirect_targets[path.stem] = best["slug"]

    operations = []
    for page in planned:
        slug = page["slug"]
        path = Path(page["path"])
        content = page["content"]
        operations.append({
            "op_type": "INDEX_WRITE", "target_memory_id": f"wiki:{slug}",
            "path": str(path), "content": content,
            "source_memory_ids": page.get("source_memory_ids") or [],
            "ledger_after": {"topic_pages": [
                _topic_page(page, slug, path, content, run_id)
            ]},
        })

    for old_slug, new_slug in sorted(redirect_targets.items()):
        if old_slug == new_slug or (
            new_slug not in planned_by_slug and not (base / f"{new_slug}.md").is_file()
        ):
            continue
        path = base / f"{old_slug}.md"
        content = f"MOVED TO [[{new_slug}]]\n"
        source_page = planned_by_slug.get(new_slug) or {}
        old_text = path.read_text(encoding="utf-8") if path.is_file() else ""
        old_sources = [str(value) for value in _front_matter_value(old_text, "source_memory_ids") or []]
        source_page = {
            **source_page,
            "source_memory_ids": list(dict.fromkeys([
                *old_sources, *(source_page.get("source_memory_ids") or [])
            ])),
        }
        operations.append({
            "op_type": "INDEX_WRITE", "target_memory_id": f"wiki:{old_slug}",
            "path": str(path), "content": content,
            "source_memory_ids": source_page["source_memory_ids"],
            "ledger_after": {"topic_pages": [
                _topic_page(source_page, old_slug, path, content, run_id,
                            status="redirected", redirect_to_slug=new_slug)
            ]},
        })

    index_path = base / "index.md"
    existing = {
        path.stem for path in base.glob("*.md")
        if path.stem != "index" and _redirect_target(base, path.stem) is not None
    } if base.is_dir() else set()
    slugs = sorted(existing | set(planned_by_slug) | set(redirect_targets))
    index_content = "\n".join(f"- [[{slug}]]" for slug in slugs) + "\n"
    source_ids = sorted({
        str(value) for page in planned for value in page.get("source_memory_ids") or []
    })
    index_page = {"slug": "index", "title": "index", "source_memory_ids": source_ids}
    operations.append({
        "op_type": "INDEX_WRITE", "target_memory_id": "wiki:index",
        "path": str(index_path), "content": index_content,
        "source_memory_ids": source_ids,
        "ledger_after": {"topic_pages": [
            _topic_page(index_page, "index", index_path, index_content, run_id)
        ]},
    })

    proposed = [
        {"slug": page["slug"], "content": page["content"]} for page in planned
    ] + [
        {"slug": operation["target_memory_id"][5:], "content": operation["content"]}
        for operation in operations
        if operation["target_memory_id"].startswith("wiki:")
        and operation["target_memory_id"] != "wiki:index"
        and operation["target_memory_id"][5:] not in planned_by_slug
    ] + [{"slug": "index", "content": index_content}]
    link_check = validate_links(cfg, pages=proposed)
    if link_check["status"] != "VALIDATED":
        raise ValueError(f"wiki page has broken links: {link_check['broken']}")
    return operations

__all__ = [
    "write_pages", "publish_pages", "compile_pages", "rename_page", "validate_links",
    "read_page", "list_pages", "topic_slugs", "page_operations",
]
