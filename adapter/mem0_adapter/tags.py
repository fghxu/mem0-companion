"""First-class tags and ``#hashtag`` extraction (recall-fidelity spec §3.1).

Pure stdlib (RF-6/RF-7). Explicit tags are normalized with ``normalize_tag``
unchanged from the spec; ``extract_hashtags`` additionally strips trailing
punctuation (``._/-``) from matches and accepts single-letter tags, per
TDD §0 item 10.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

MAX_TAGS = 20
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,63}$")
_FENCED_CODE_RE = re.compile(
    r"(?ms)(^```[^\n]*\n.*?^```|^~~~[^\n]*\n.*?^~~~|```.*?```|~~~.*?~~~)"
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
# Preceded by start-of-string or whitespace; starts with ASCII letter so #123,
# markdown headings ("# Title"), and URL fragments ("https://x#sec") never
# match. Single-letter tags are allowed (TDD §0 item 10); trailing ``._/-``
# punctuation is stripped after matching, and the lookahead includes ``}``
# (TDD §0 item 22).
_HASHTAG_RE = re.compile(
    r"(?<!\S)#([A-Za-z][A-Za-z0-9._/-]{0,63})(?=$|[\s,.;:!?)\]\"'\}])"
)


def has_fenced_code(text: str) -> bool:
    return bool(_FENCED_CODE_RE.search(text or ""))


def normalize_tag(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lstrip("#").strip().lower()
    if not cleaned or not _TAG_RE.match(cleaned):
        return None
    return cleaned


def normalize_tags(
    values: Iterable[Any] | None, *, max_tags: int = MAX_TAGS
) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        tag = normalize_tag(item)
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
            if len(out) >= max_tags:
                break
    return out


def extract_hashtags(text: str, *, max_tags: int = MAX_TAGS) -> list[str]:
    if not text:
        return []
    stripped = _FENCED_CODE_RE.sub("\n", text)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    raw = [m.group(1).rstrip("._/-") for m in _HASHTAG_RE.finditer(stripped)]
    return normalize_tags(raw, max_tags=max_tags)


def merge_tags(
    explicit: Iterable[Any] | None,
    text: str = "",
    *,
    max_tags: int = MAX_TAGS,
) -> list[str]:
    combined = list(explicit or []) + extract_hashtags(text, max_tags=max_tags)
    return normalize_tags(combined, max_tags=max_tags)
