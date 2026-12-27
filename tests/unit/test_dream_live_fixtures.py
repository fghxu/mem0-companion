"""Offline regressions for the OPERATOR live-test fixture setup."""
from __future__ import annotations

import importlib.util
import socket
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIVE_MODULES = (
    ROOT / "tests" / "integration" / "test_dream_live.py",
    ROOT / "tests" / "integration" / "test_reinforce_live.py",
)


def _load_live_module(path: Path, monkeypatch):
    monkeypatch.setattr(
        socket, "create_connection",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    )
    spec = importlib.util.spec_from_file_location(f"_live_fixture_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install_fake_mem0(monkeypatch, *, fail: bool):
    configs = []

    class Memory:
        def __init__(self):
            self.closed = False

        @classmethod
        def from_config(cls, config):
            configs.append(config)
            if fail:
                raise RuntimeError("setup failed")
            return cls()

        def close(self):
            self.closed = True

    mem0 = types.ModuleType("mem0")
    mem0.Memory = Memory
    monkeypatch.setitem(sys.modules, "mem0", mem0)
    monkeypatch.setitem(sys.modules, "fastembed", types.ModuleType("fastembed"))
    return configs


class _Client:
    def __init__(self):
        self.dropped = False

    def drop(self):
        self.dropped = True


@pytest.mark.parametrize("path", LIVE_MODULES, ids=lambda path: path.stem)
def test_live_scope_drops_collection_when_close_fails(path, tmp_path, monkeypatch):
    module = _load_live_module(path, monkeypatch)
    configs = _install_fake_mem0(monkeypatch, fail=False)
    client = _Client()
    monkeypatch.setattr(
        module.QdrantRest, "for_cfg", classmethod(lambda cls, cfg: client),
    )
    memory = module.scope.__wrapped__
    generator = memory(tmp_path, monkeypatch)
    uid, cfg, client, mem = next(generator)
    monkeypatch.setattr(mem, "close", lambda: (_ for _ in ()).throw(RuntimeError("close failed")))
    with pytest.raises(RuntimeError, match="close failed"):
        next(generator)
    assert client.dropped


@pytest.mark.parametrize("path", LIVE_MODULES, ids=lambda path: path.stem)
def test_live_scope_cleans_up_when_memory_setup_fails(path, tmp_path, monkeypatch):
    module = _load_live_module(path, monkeypatch)
    _install_fake_mem0(monkeypatch, fail=True)
    client = _Client()
    monkeypatch.setattr(
        module.QdrantRest, "for_cfg", classmethod(lambda cls, cfg: client),
    )

    generator = module.scope.__wrapped__(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="setup failed"):
        next(generator)
    assert client.dropped


@pytest.mark.parametrize("path", LIVE_MODULES, ids=lambda path: path.stem)
def test_live_scope_uses_offline_openai_provider(path, tmp_path, monkeypatch):
    module = _load_live_module(path, monkeypatch)
    configs = _install_fake_mem0(monkeypatch, fail=False)
    client = _Client()
    monkeypatch.setattr(
        module.QdrantRest, "for_cfg", classmethod(lambda cls, cfg: client),
    )

    generator = module.scope.__wrapped__(tmp_path, monkeypatch)
    next(generator)
    assert configs[0]["llm"] == {
        "provider": "openai",
        "config": {
            "model": "unused",
            "api_key": "dummy",
            "openai_base_url": "http://127.0.0.1:9/v1",
        },
    }
    with pytest.raises(StopIteration):
        next(generator)
    assert client.dropped
