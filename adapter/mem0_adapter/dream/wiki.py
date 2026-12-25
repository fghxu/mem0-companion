"""Phase 2 user-scoped wiki pages, redirects and link validation."""
from __future__ import annotations

import re
from pathlib import Path

from mem0_adapter import orientation

_LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")


def _root(cfg, root: Path | None) -> Path:
    return Path(root) if root is not None else Path(cfg.shared_dir) / "dream" / "wiki" / orientation.safe_user_id(cfg.user_id)


def write_pages(cfg, pages: list[dict], *, root: Path | None = None) -> list[Path]:
    if not (getattr(cfg, "dream", {}) or {}).get("wiki_enabled", False):
        return []
    base = _root(cfg, root)
    base.mkdir(parents=True, exist_ok=True)
    limit = int((getattr(cfg, "dream", {}) or {}).get("wiki_max_lines_per_page", 600))
    written = []
    for page in pages:
        slug = str(page["slug"])
        lines = list(page.get("lines") or [])
        chunks = [lines[index:index + limit] for index in range(0, len(lines), limit)] or [[]]
        for index, chunk in enumerate(chunks):
            name = slug if index == 0 else f"{slug}-{index + 1}"
            path = base / f"{name}.md"
            path.write_text("\n".join(chunk) + ("\n" if chunk else ""), encoding="utf-8")
            written.append(path)
    index = base / "index.md"
    index.write_text("\n".join(f"- [[{path.stem}]]" for path in written) + "\n", encoding="utf-8")
    return written


def rename_page(cfg, old_slug: str, new_slug: str, *, root: Path | None = None) -> Path:
    base = _root(cfg, root)
    stub = base / f"{old_slug}.md"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(f"MOVED TO [[{new_slug}]]\n", encoding="utf-8")
    return stub


def validate_links(cfg, *, root: Path | None = None) -> dict:
    base = _root(cfg, root)
    targets = {path.stem for path in base.glob("*.md")}
    broken = []
    for path in base.glob("*.md"):
        for slug in _LINK_RE.findall(path.read_text(encoding="utf-8")):
            if slug not in targets:
                broken.append(slug)
    return {"status": "REJECTED" if broken else "VALIDATED", "broken": sorted(set(broken))}


def read_page(cfg, slug: str, *, root: Path | None = None) -> str:
    base = _root(cfg, root)
    seen = set()
    while slug not in seen:
        seen.add(slug)
        path = base / f"{slug}.md"
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8").strip()
        match = _LINK_RE.fullmatch(text.replace("MOVED TO ", ""))
        if not match:
            return text
        slug = match.group(1)
    return ""


def list_pages(cfg, *, root: Path | None = None) -> list[str]:
    base = _root(cfg, root)
    return sorted(path.stem for path in base.glob("*.md") if path.stem != "index")


__all__ = ["write_pages", "rename_page", "validate_links", "read_page", "list_pages"]
