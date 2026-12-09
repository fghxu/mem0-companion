"""Stack-factory indirection: the adapter must not be welded to one machine's file
layout.

The bootstrap that returns a configured mem0 ``Memory`` is *not* part of mem0 itself —
each local stack ships its own module under its own name (``mem0_local:get_memory`` on
one PC, ``mem0_mcp:build_memory`` on another). These tests pin the discovery, the
resolution, the error surface, and the topology fallback that lets a code-configured
stack work with no ``config.json``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import mem0_adapter.install as inst
import mem0_adapter.local_swap as swp
import mem0_adapter.recall as recall


def _is_stack_root(entry: str) -> bool:
    """A sys.path entry injected by the live tests (a mem0 install root)."""
    try:
        d = Path(entry)
        return d.is_dir() and (any((d / f"{m}.py").exists() for m in ("mem0_local", "mem0_mcp")))
    except OSError:
        return False


@pytest.fixture(autouse=True)
def _isolated_stack_path():
    """Live tests elsewhere inject the *real* stack root into sys.path and never remove
    it; a stale entry would make a deliberately-missing factory module importable and
    silently skip the error paths. Model a fresh process instead."""
    saved_path = list(sys.path)
    saved_modules = set(sys.modules)
    sys.path[:] = [p for p in sys.path if not _is_stack_root(p)]
    for name in ("mem0_local", "mem0_mcp"):
        sys.modules.pop(name, None)
    try:
        yield
    finally:
        sys.path[:] = saved_path
        for name in set(sys.modules) - saved_modules:
            del sys.modules[name]


class _Cfg:
    """Minimal stand-in for Config (only what the factory/topology paths read)."""

    def __init__(self, **kw):
        self.mem0_install = kw.get("mem0_install", "")
        self.mem0_factory = kw.get("mem0_factory", "")
        self._topology = kw.get("stack_topology", {})
        self.config_path = "config.json"

    def get(self, key, default=None):
        return self._topology if key == "stack_topology" else default


# ---------------------------------------------------------------- factory spec


def test_spec_default_is_historical_shape():
    assert swp.parse_factory_spec("") == ("mem0_local", "get_memory")
    assert swp.parse_factory_spec(None) == ("mem0_local", "get_memory")


def test_spec_bare_module_implies_get_memory():
    assert swp.parse_factory_spec("mem0_mcp") == ("mem0_mcp", "get_memory")


def test_spec_module_and_function():
    assert swp.parse_factory_spec("mem0_mcp:build_memory") == ("mem0_mcp", "build_memory")


def test_spec_missing_module_raises():
    with pytest.raises(swp.LocalSwapError):
        swp.parse_factory_spec(":get_memory")


# ---------------------------------------------------------------- resolve_factory


def test_resolve_factory_uses_configured_module(tmp_path, monkeypatch):
    # A stack that exposes build_memory (not get_memory) must work with no adapter
    # change -- only mem0_factory.
    (tmp_path / "other_stack.py").write_text(
        "def build_memory():\n    return 'memory-from-other-stack'\n", encoding="utf-8"
    )
    cfg = _Cfg(mem0_install=str(tmp_path), mem0_factory="other_stack:build_memory")
    swp.reset_memory_singleton()
    try:
        assert swp.memory(cfg) == "memory-from-other-stack"
    finally:
        swp.reset_memory_singleton()


def test_resolve_factory_reports_candidates_on_missing_module(tmp_path):
    (tmp_path / "mem0_mcp.py").write_text("def build_memory():\n    return 1\n", encoding="utf-8")
    cfg = _Cfg(mem0_install=str(tmp_path), mem0_factory="mem0_local:get_memory")
    with pytest.raises(swp.LocalSwapError) as exc:
        swp.resolve_factory(cfg)
    assert "mem0_factory" in str(exc.value)


def test_resolve_factory_missing_attribute(tmp_path):
    (tmp_path / "stack_mod.py").write_text("x = 1\n", encoding="utf-8")
    cfg = _Cfg(mem0_install=str(tmp_path), mem0_factory="stack_mod:get_memory")
    with pytest.raises(swp.LocalSwapError) as exc:
        swp.resolve_factory(cfg)
    assert "no attribute" in str(exc.value)


def test_resolve_factory_non_callable(tmp_path):
    (tmp_path / "stack_mod2.py").write_text("get_memory = 42\n", encoding="utf-8")
    cfg = _Cfg(mem0_install=str(tmp_path), mem0_factory="stack_mod2:get_memory")
    with pytest.raises(swp.LocalSwapError) as exc:
        swp.resolve_factory(cfg)
    assert "not callable" in str(exc.value)


# ---------------------------------------------------------------- probe / scan


def test_scan_finds_factory_names(tmp_path):
    (tmp_path / "mem0_local.py").write_text("def get_memory():\n    pass\n", encoding="utf-8")
    (tmp_path / "mem0_mcp.py").write_text("def build_memory():\n    pass\n", encoding="utf-8")
    (tmp_path / "helper.py").write_text("def load_config():\n    pass\n", encoding="utf-8")
    specs = [c["spec"] for c in inst.scan_stack_factories(tmp_path)]
    assert specs == ["mem0_local:get_memory", "mem0_mcp:build_memory"]


def test_scan_ignores_nested_and_broken(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.py").write_text("def get_memory():\n    pass\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def get_memory(:\n", encoding="utf-8")
    assert inst.scan_stack_factories(tmp_path) == []
    assert inst.scan_stack_factories(tmp_path / "nowhere") == []


def test_probe_stack_ok(tmp_path, monkeypatch):
    (tmp_path / "probe_stack_mod.py").write_text(
        "def build_memory():\n    return 1\n", encoding="utf-8"
    )
    res = inst.probe_stack(mem0_install=str(tmp_path), factory="probe_stack_mod:build_memory")
    assert res["ok"] is True and res["factory"] == "probe_stack_mod:build_memory"


def test_probe_stack_failure_lists_candidates(tmp_path):
    (tmp_path / "mem0_mcp.py").write_text("def build_memory():\n    pass\n", encoding="utf-8")
    res = inst.probe_stack(mem0_install=str(tmp_path), factory="mem0_local:get_memory")
    assert res["ok"] is False
    assert "ImportError" in res["error"] or "ModuleNotFound" in res["error"]
    assert res["candidates"] == ["mem0_mcp:build_memory"]


def test_probe_stack_empty_factory_reports_candidates(tmp_path):
    (tmp_path / "mem0_local.py").write_text("def get_memory():\n    pass\n", encoding="utf-8")
    res = inst.probe_stack(mem0_install=str(tmp_path), factory="")
    assert res["ok"] is False and res["candidates"] == ["mem0_local:get_memory"]


# ---------------------------------------------------------------- topology layering


def test_topology_reads_stack_config(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "vector_store": {"config": {"host": "10.0.0.5", "port": 7000,
                                            "collection_name": "coll"}},
                "embedder": {"config": {"model": "m-x", "embedding_dims": 512}},
            }
        ),
        encoding="utf-8",
    )
    topo = recall.load_topology(_Cfg(mem0_install=str(tmp_path)))
    assert topo == {"host": "10.0.0.5", "port": 7000, "collection": "coll",
                    "embed_model": "m-x", "dims": 512}


def test_topology_survives_missing_stack_config(tmp_path):
    # A stack wired in code has no config.json -- defaults, never a crash.
    topo = recall.load_topology(_Cfg(mem0_install=str(tmp_path / "absent")))
    assert topo["host"] == "127.0.0.1" and topo["port"] == 6333
    assert topo["collection"] == "mem0" and topo["dims"] == 384


def test_topology_overrides_beat_stack_config(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"vector_store": {"config": {"host": "10.0.0.5", "port": 7000}}}),
        encoding="utf-8",
    )
    cfg = _Cfg(
        mem0_install=str(tmp_path),
        stack_topology={"host": "127.0.0.1", "port": 6333, "collection": "mine", "dims": 1024},
    )
    topo = recall.load_topology(cfg)
    assert topo["host"] == "127.0.0.1" and topo["port"] == 6333
    assert topo["collection"] == "mine" and topo["dims"] == 1024
    assert topo["embed_model"] == "BAAI/bge-small-en-v1.5"  # untouched default


def test_topology_blank_overrides_are_ignored(tmp_path):
    cfg = _Cfg(mem0_install=str(tmp_path / "absent"),
               stack_topology={"host": "  ", "port": None})
    assert recall.load_topology(cfg)["host"] == "127.0.0.1"


# ---------------------------------------------------------------- config wiring


def test_config_exposes_factory_and_topology(tmp_path):
    from mem0_adapter.config import load_config

    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.mem0_factory == "mem0_local:get_memory"
    assert cfg.get("stack_topology")["host"] == ""

    cfg2 = load_config(
        data_dir=tmp_path,
        env={"MEM0_CODE_MEM0_FACTORY": "mem0_mcp:build_memory"},
    )
    assert cfg2.mem0_factory == "mem0_mcp:build_memory"
