"""TC-PI-50…54 — companion CRUD (Phase B).

These make it safe to remove `mem0-local` entirely: list, update, and delete
must exist on the provenance-aware surface, with no `user_id` argument and no
loss of the original session link.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import mem0_adapter.local_swap as swp
from mem0_adapter import conversation_mcp as mcp
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


class FakeMemory:
    def __init__(self):
        self.calls: list[tuple] = []
        self.items = [
            {"id": "mem-1", "memory": "Use Redis for caching.",
             "metadata": {"session_id": "sess-old", "host": "vscode",
                          "machine": "machine-1", "project_id": "proj-1"}},
            {"id": "mem-2", "memory": "Cap backoff at five seconds.",
             "metadata": {"session_id": "sess-old", "host": "vscode",
                          "machine": "machine-1", "project_id": "proj-1"}},
        ]

    # mem0 2.x: entity ids must ride in `filters`, the cap is `top_k`, and
    # update() takes `text` (`data=` is a deprecated alias).
    def get_all(self, *, filters=None, top_k=20, **kwargs):
        self.calls.append(("get_all", {"filters": filters, "top_k": top_k, **kwargs}))
        return {"results": list(self.items)}

    def update(self, memory_id, text=None, **kwargs):
        self.calls.append(("update", memory_id, text, kwargs))
        return {"id": memory_id, "memory": text}

    def delete(self, memory_id, **kwargs):
        self.calls.append(("delete", memory_id, kwargs))
        return {"id": memory_id}


class Registry:
    def __init__(self, cfg):
        self._registry = open_registry(cfg)
        self.tombstones: list[str] = []

    def link_memory(self, memory_id, machine, session_id, **kwargs):
        self._registry.link_memory(memory_id, machine, session_id, **kwargs)

    def session_for_memory(self, memory_id):
        return self._registry.session_for_memory(memory_id)

    def get_session(self, machine, session_id):
        return self._registry.get_session(machine, session_id)

    def tombstone(self, memory_id, reason=None, **kwargs):
        self.tombstones.append(memory_id)
        return self._registry.tombstone(memory_id, reason=reason or "delete")

    def get_tombstone(self, memory_id):
        if memory_id in self.tombstones:
            return {"memory_id": memory_id, "reason": "memory_delete"}
        return self._registry.get_tombstone(memory_id)

    def is_dup_marked(self, memory_id):
        return False

    def close(self):
        self._registry.close()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    return config


@pytest.fixture
def registry(cfg):
    reg = Registry(cfg)
    yield reg
    reg.close()


@pytest.fixture
def ctx(cfg, registry):
    return SimpleNamespace(cfg=cfg, registry=registry, machine_id=cfg.machine_id,
                           repo_for=lambda cwd: None)


@pytest.fixture
def fake_memory(monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda *_a, **_k: fake)
    return fake


def tool(name: str) -> dict:
    for definition in mcp.TOOL_DEFS:
        if definition["name"] == name:
            return definition
    pytest.fail(f"tool {name!r} is not defined on mem0-companion")


def link(registry, cfg, memory_id: str, session_id: str, **session) -> None:
    """Create the session row first: memories has an FK to sessions."""
    registry._registry.upsert_session(cfg.machine_id, session_id, {
        "origin": "live", "source_agent": "vscode-copilot", "host": "vscode",
        "parser": "copilot-events", "parser_version": "1",
        **session,
    })
    registry.link_memory(memory_id, cfg.machine_id, session_id)


# ---------------------------------------------------------------- TC-PI-50


def test_pi_50_memory_list_returns_provenance(ctx, cfg, fake_memory, registry):
    link(registry, cfg, "mem-1", "sess-old", title="caching chat",
         workspace_path="C:/p", project_id="proj-1")
    out = mcp.call_memory_list(ctx, {"limit": 5})

    assert out["count"] == 2
    row = next(r for r in out["memories"] if r["id"] == "mem-1")
    assert row["session_id"] == "sess-old"
    assert row["title"] == "caching chat"
    assert row["memory_id"] == "mem-1"      # alias required by PI-4.1
    assert "reopen_kind" in row
    call = fake_memory.calls[0][1]
    assert call["filters"] == {"user_id": cfg.user_id}
    assert call["top_k"] == 5
    assert "user_id" not in call             # mem0 2.x rejects a top-level entity kwarg


def test_pi_50_memory_list_has_no_user_id_argument():
    props = tool("memory_list")["inputSchema"]["properties"]
    assert "user_id" not in props


# ---------------------------------------------------------------- TC-PI-51


def test_pi_51_memory_update_preserves_the_session_link(ctx, cfg, fake_memory, registry):
    link(registry, cfg, "mem-1", "sess-original")
    out = mcp.call_memory_update(
        ctx, {"memory_id": "mem-1", "text": "Use Redis 7 for caching."}
    )
    assert out["status"] == "ok"
    assert out["memory_id"] == "mem-1"
    row = registry.session_for_memory("mem-1")
    assert row["session_id"] == "sess-original"
    update = next(call for call in fake_memory.calls if call[0] == "update")
    assert update[2] == "Use Redis 7 for caching."   # update(memory_id, text=...)
    assert "data" not in update[3]


def test_pi_51_memory_update_requires_text_and_id():
    assert tool("memory_update")["inputSchema"]["required"] == ["memory_id", "text"]
    assert "user_id" not in tool("memory_update")["inputSchema"]["properties"]


# ---------------------------------------------------------------- TC-PI-52


def test_pi_52_memory_delete_removes_and_tombstones(ctx, fake_memory, registry):
    out = mcp.call_memory_delete(ctx, {"memory_id": "mem-2"})
    assert out["status"] == "ok"
    assert out["memory_id"] == "mem-2"
    assert "mem-2" in registry.tombstones
    assert any(call[0] == "delete" for call in fake_memory.calls)


def test_pi_52_memory_delete_has_no_user_id_argument():
    assert "user_id" not in tool("memory_delete")["inputSchema"]["properties"]


# ---------------------------------------------------------------- TC-PI-53


def test_pi_53_deleted_memory_sources_reports_the_tombstone(
    ctx, cfg, fake_memory, registry, monkeypatch
):
    link(registry, cfg, "mem-3", "sess-old")
    mcp.call_memory_delete(ctx, {"memory_id": "mem-3"})
    monkeypatch.setattr(swp, "payload_for_memory", lambda *_a, **_k: None)
    with pytest.raises(mcp.ToolInputError) as exc:
        mcp.call_memory_sources(ctx, {"memory_id": "mem-3"})
    assert "tombstoned" in str(exc.value)


def test_pi_53b_tombstone_message_reports_the_stored_reason(
    ctx, cfg, fake_memory, registry, monkeypatch
):
    """A user delete must not be reported as a dedupe tombstone (live PI-ACT-18)."""
    link(registry, cfg, "mem-3b", "sess-old")
    mcp.call_memory_delete(ctx, {"memory_id": "mem-3b"})
    monkeypatch.setattr(swp, "payload_for_memory", lambda *_a, **_k: None)
    with pytest.raises(mcp.ToolInputError) as exc:
        mcp.call_memory_sources(ctx, {"memory_id": "mem-3b"})
    msg = str(exc.value)
    assert "dedupe" not in msg, msg
    assert "memory_delete" in msg, msg


# ---------------------------------------------------------------- TC-PI-54


def test_pi_54_crud_is_on_the_companion_only():
    names = {t["name"] for t in mcp.TOOL_DEFS}
    assert {"memory_list", "memory_update", "memory_delete"} <= names
    for name in ("memory_list", "memory_update", "memory_delete"):
        assert "user_id" not in tool(name)["inputSchema"]["properties"]
