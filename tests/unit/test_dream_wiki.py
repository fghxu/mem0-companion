"""TC-DRM-56 for Phase 2 wiki pages and link validation."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_tc_drm_56_pages_stay_within_line_limit(make_cfg, tmp_path):
    """TC-DRM-56 (DRM-12.1): pages are split at wiki_max_lines_per_page."""
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True, "wiki_max_lines_per_page": 5}})
    pages = wiki.write_pages(
        cfg, [{"slug": "topic", "lines": [f"line {i}" for i in range(12)]}], root=tmp_path,
    )
    assert len(pages) > 1
    for page in pages:
        assert len(page.read_text().splitlines()) <= 5


def test_tc_drm_56_rename_leaves_moved_stub(make_cfg, tmp_path):
    """TC-DRM-56 (DRM-12.2): a renamed slug leaves a MOVED TO stub."""
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    wiki.write_pages(cfg, [{"slug": "new-slug", "lines": ["content"]}], root=tmp_path)
    wiki.write_pages(cfg, [{"slug": "old-slug", "lines": ["old content"]}], root=tmp_path)
    stub = wiki.rename_page(cfg, "old-slug", "new-slug", root=tmp_path)
    assert stub.read_text().strip() == "MOVED TO [[new-slug]]"


def test_tc_drm_56_broken_links_are_rejected(make_cfg, tmp_path):
    """TC-DRM-56 (DRM-12.3): every wiki link must resolve to an active or redirected page."""
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    wiki.write_pages(cfg, [{"slug": "a", "lines": ["[[missing]]"]}], root=tmp_path)
    result = wiki.validate_links(cfg, root=tmp_path)
    assert result["status"] == "REJECTED"
    assert "missing" in result["broken"]


def test_tc_drm_56_wiki_bytes_count_toward_antiborges(make_cfg):
    """TC-DRM-56 (DRM-12.4): wiki bytes are included in the Anti-Borges numerator."""
    from mem0_adapter.dream import validator

    rejected = validator.enforce_antiborges(
        make_cfg(config_json={"dream": {"max_dream_to_atomic_char_ratio": 0.0}}),
        [{"proposal_id": "wiki", "action_type": "INDEX_WRITE", "text": "x" * 5000}],
        active_atomic_chars=100, active_artifact_chars=0, wiki_bytes=5000,
    )
    assert rejected


def test_tc_drm_56_wiki_tools_follow_redirects(make_cfg, tmp_path):
    """TC-DRM-56 (DRM-12.5): wiki_read follows redirects and stays user-scoped."""
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    wiki.write_pages(cfg, [{"slug": "target", "lines": ["target content"]}], root=tmp_path)
    wiki.write_pages(cfg, [{"slug": "old", "lines": ["old content"]}], root=tmp_path)
    wiki.rename_page(cfg, "old", "target", root=tmp_path)
    assert wiki.read_page(cfg, "old", root=tmp_path) == "target content"
    assert wiki.list_pages(cfg, root=tmp_path)
