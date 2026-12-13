"""TC-SWP-05 + the pure (no-network) helpers of the local swap layer (DESIGN §5).

The live search/flush behavior (TC-SWP-01..04, 06..10) lives in the integration
tests; here we pin the deterministic pieces: the sentinel key, the OSS-correct
filter builder, the ranking formula, and the doctor shape.
"""
from __future__ import annotations

import time

import pytest

import mem0_adapter.local_swap as swp


# ---------------------------------------------------------------- TC-SWP-05


def test_swp_05_real_key_ignored_sentinel_returned(capsys, monkeypatch):
    # plan TC-SWP-03 (_local_api_key() -> "local-stack")
    monkeypatch.setenv("MEM0_API_KEY", "mk-live-should-never-be-used")
    key = swp._local_api_key()
    assert key == swp.LOCAL_API_KEY_SENTINEL == "local-stack"
    err = capsys.readouterr().err
    assert "MEM0_API_KEY" in err and "local-only" in err


def test_swp_05_no_key_no_warning(capsys, monkeypatch):
    for name in ("MEM0_API_KEY", "PLUGIN_OPTION_API_KEY",
                 "CLAUDE_PLUGIN_OPTION_API_KEY", "CLAUDE_PLUGIN_OPTION_MEM0_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert swp._local_api_key() == "local-stack"
    assert "MEM0_API_KEY" not in capsys.readouterr().err


# ---------------------------------------------------------------- §5.4 filter builder


class _Repo:
    def __init__(self, project_id, app_id="app", identity="id", directory=""):
        self.project_id = project_id
        self.app_id = app_id
        self.identity = identity
        self.directory = directory


def _has(filters: dict, key: str, value=None) -> bool:
    if key in filters and (value is None or filters[key] == value):
        return True
    for operator in ("AND", "OR"):
        for part in filters.get(operator, []) or []:
            if isinstance(part, dict) and _has(part, key, value):
                return True
    return False


def test_filters_repo_scope_uses_project_id_only():
    f = swp._build_search_filters("frank", _Repo("projX"), scope="repo", run_id=None)
    assert _has(f, "user_id", "frank")
    assert _has(f, "project_id", "projX")
    assert not _has(f, "app_id")
    assert not _has(f, "agent_id")


def test_filters_global_scope_is_user_only():
    f = swp._build_search_filters("frank", _Repo("projX"), scope="global", run_id=None)
    assert f == {"user_id": "frank"}


def test_filters_mine_scope_is_user_only():
    f = swp._build_search_filters("frank", _Repo("projX"), scope="mine", run_id=None)
    assert f == {"user_id": "frank"}


def test_filters_dir_scope_adds_dirs_contains():
    f = swp._build_search_filters("frank", _Repo("projX", directory="src/app"),
                                  scope="dir", run_id=None)
    assert _has(f, "user_id", "frank")
    assert _has(f, "project_id", "projX")
    assert _has(f, "dirs", {"contains": "src/app"})


def test_filters_run_id_added():
    f = swp._build_search_filters("frank", _Repo("projX"), scope="mine", run_id="sess-9")
    assert f == {"user_id": "frank", "run_id": "sess-9"}


def test_filters_invalid_identity_is_rejected():
    with pytest.raises(ValueError):
        swp._build_search_filters("", _Repo("projX"), scope="global", run_id=None)


# ---------------------------------------------------------------- §5.5 ranking


def _mem(score, project, *, session_start=None, created_at=None, mid="m"):
    md = {"project_id": project}
    if session_start:
        md["session_start"] = session_start
    return {"id": mid, "score": score, "memory": "x", "metadata": md,
            "created_at": created_at or "2020-01-01T00:00:00+00:00"}


def test_rank_project_and_recency_beat_raw_vector():
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    stale_other = _mem(0.90, "other", created_at="2019-01-01T00:00:00+00:00", mid="A")
    fresh_same = _mem(0.80, "projX", session_start=now, mid="B")
    ranked = swp._rank([stale_other, fresh_same], current_project="projX")
    # B: 0.65*0.80 + 0.25*1 + 0.10*1 = 0.87 ; A: 0.65*0.90 + ~0 + 0 = 0.585
    assert [m["id"] for m in ranked] == ["B", "A"]


def test_rank_preserves_vector_order_when_equal_context():
    a = _mem(0.95, "projX", session_start="2026-01-01T00:00:00+00:00", mid="hi")
    b = _mem(0.50, "projX", session_start="2026-01-01T00:00:00+00:00", mid="lo")
    assert [m["id"] for m in swp._rank([b, a], current_project="projX")] == ["hi", "lo"]


def test_rank_clamps_out_of_range_scores():
    weird = _mem(1.7, "projX", mid="w")
    ranked = swp._rank([weird], current_project="projX")
    assert len(ranked) == 1  # no crash, score clamped to [0,1]


# ---------------------------------------------------------------- §5.6 doctor


def test_doctor_shape(tmp_path, monkeypatch):
    from mem0_adapter.config import load_config

    cfg = load_config(data_dir=tmp_path / "cfg", env={})
    monkeypatch.setattr(swp, "_probe_tcp", lambda host, port, timeout=1.0: True)
    d = swp._local_doctor(cfg=cfg)
    assert d["status"] == "ok"
    assert d["mode"] == "local"
    assert set(("qdrant", "llm", "store")).issubset(d)
    assert d["qdrant"] is True and d["llm"] is True
    assert str(tmp_path) in str(d["store"])


def test_doctor_reports_down_endpoints(tmp_path, monkeypatch):
    from mem0_adapter.config import load_config

    cfg = load_config(data_dir=tmp_path / "cfg", env={})
    monkeypatch.setattr(swp, "_probe_tcp", lambda host, port, timeout=1.0: False)
    d = swp._local_doctor(cfg=cfg)
    assert d["qdrant"] is False and d["llm"] is False


# ---------------------------------------------------------------- §5.9 drift guard


def test_apply_raises_on_missing_upstream_symbol():
    ns = {"api_key": lambda: "x"}  # missing flush_session etc.
    with pytest.raises(swp.LocalSwapError):
        swp.apply(ns)


def test_apply_is_idempotent_and_rebinds():
    # plan TC-SWP-02 (apply(ns) twice -> idempotent, no error)
    ns = {name: (lambda: "orig") for name in swp.REQUIRED_UPSTREAM_SYMBOLS}
    swp.apply(ns)
    first = ns["flush_session"]
    swp.apply(ns)  # second call must not re-wrap or error
    assert ns["flush_session"] is first
    assert ns["flush_session"] is swp.local_flush_session
