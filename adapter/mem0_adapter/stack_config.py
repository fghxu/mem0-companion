"""Provider-template resolution decoupled from the stack bootstrap (F6, RC-6).

``llm.base_config`` decides where the mem0 config *template* (everything except
the ``llm`` section) comes from:

* ``"auto"`` (default) — try the stack factory module's ``load_config()`` (the
  module named by ``cfg.mem0_factory``), then ``<mem0_install>/config.json``;
* ``"none"`` — never touch the stack; build from ``cfg.stack_topology`` when it
  is complete;
* any other value — a path to a JSON file (BOM-tolerant, ``${ENV}``-expanded,
  relative paths resolve against the adapter data dir).

Every exception from a stack loader — ``check_llm()`` raising at import time,
``sys.exit`` (a ``BaseException``), a broken file — is caught here. A stack-side
failure must never block a Bedrock/Anthropic/OpenAI extraction (S601).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from mem0_adapter import local_swap
from mem0_adapter.config import Config
from mem0_adapter.llm_provider import LLMProviderError
from mem0_adapter.platforms import log_stderr

#: stack_topology keys whose absence makes a "none" build impossible.
_TOPOLOGY_REQUIRED = ("host", "port")

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

#: Fallback warnings are emitted once per distinct message per process (S601).
_warned: set[str] = set()


def _warn_once(message: str) -> None:
    if message in _warned:
        return
    _warned.add(message)
    log_stderr(f"mem0-companion: {message}")


def _expand_env(text: str) -> str:
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), text)


def _read_json(path: Path) -> dict[str, Any]:
    # utf-8-sig tolerates the BOM PowerShell's Set-Content writes (S603).
    raw = path.read_text(encoding="utf-8-sig")
    data = json.loads(_expand_env(raw))
    if not isinstance(data, dict):
        raise LLMProviderError(
            f"llm.base_config={str(path)!r} must contain a JSON object",
            reason="llm-config",
        )
    return data


def _from_explicit_path(cfg: Config, value: str) -> dict[str, Any]:
    path = Path(_expand_env(value.strip().strip('"').strip("'"))).expanduser()
    if not path.is_absolute():
        path = Path(cfg.data_dir) / path
    if not path.is_file():
        raise LLMProviderError(
            f"llm.base_config={value!r} points at a missing file: {path}",
            reason="llm-config",
        )
    try:
        return _read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise LLMProviderError(
            f"llm.base_config={value!r} is not valid JSON ({path}): {exc}",
            reason="llm-config",
        ) from exc


def _factory_load_config(cfg: Config) -> dict[str, Any] | None:
    """Call the stack factory module's ``load_config()`` if it has one.

    Catches *every* exception and BaseException (a loader calling ``sys.exit``
    must not kill the hook): S601.
    """
    try:
        local_swap._inject_stack_path(cfg)  # noqa: SLF001 - documented stack seam
        module_name, _func = local_swap.parse_factory_spec(
            getattr(cfg, "mem0_factory", ""))
        module = __import__(module_name, fromlist=["load_config"])
        loader = getattr(module, "load_config", None)
        if not callable(loader):
            return None
        data = loader()
        return data if isinstance(data, dict) else None
    except BaseException as exc:  # noqa: BLE001 - S601: any stack failure degrades
        _warn_once(
            f"stack load_config() failed ({type(exc).__name__}: {exc}); "
            "falling back to base_config sources"
        )
        return None


def _install_config_json(cfg: Config) -> dict[str, Any] | None:
    root = str(getattr(cfg, "mem0_install", "") or "").strip()
    if not root:
        return None
    path = Path(root) / "config.json"
    if not path.is_file():
        return None
    try:
        return _read_json(path)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError,
            LLMProviderError) as exc:
        _warn_once(f"{path} is unreadable ({exc}); falling back to stack_topology")
        return None


def _from_topology(cfg: Config) -> dict[str, Any]:
    topo = getattr(cfg, "get", lambda _k, d=None: d)("stack_topology", {}) or {}
    missing = [key for key in _TOPOLOGY_REQUIRED
               if not str(topo.get(key) or "").strip()]
    if missing:
        raise LLMProviderError(
            "llm.base_config=none needs a complete llm.stack_topology; missing "
            f"{', '.join(missing)} (set llm.base_config to a JSON path, or fill "
            "stack_topology.host/port)",
            reason="llm-config",
        )
    host = str(topo["host"]).strip()
    port = int(topo["port"])
    collection = str(topo.get("collection") or "mem0").strip()
    embed_model = str(topo.get("embed_model") or "").strip()
    dims = topo.get("dims")
    config: dict[str, Any] = {
        "vector_store": {
            "provider": "qdrant",
            "config": {
                "host": host,
                "port": port,
                "collection_name": collection,
                "embedding_model_dims": int(dims) if dims else 384,
            },
        },
        "history_db_path": str(Path(cfg.data_dir) / "history.db"),
    }
    if embed_model:
        config["embedder"] = {
            "provider": "huggingface",
            "config": {"model": embed_model},
        }
    return config


def resolve_base_config(cfg: Config) -> dict[str, Any]:
    """Resolve the provider template per ``llm.base_config`` (never stack-only).

    Raises :class:`LLMProviderError` (reason ``llm-config``) only when no source
    can produce a template; stack failures alone degrade to the next source.
    """
    value = str((getattr(cfg, "llm", {}) or {}).get("base_config") or "auto").strip()
    key = value.lower()
    if key == "none":
        return _from_topology(cfg)
    if key == "auto":
        data = _factory_load_config(cfg)
        if data is not None:
            return data
        data = _install_config_json(cfg)
        if data is not None:
            return data
        return _from_topology(cfg)
    return _from_explicit_path(cfg, value)
