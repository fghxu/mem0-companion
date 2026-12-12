"""TC-LLM-01/02/05/06/14 — the pure logic of the extraction-LLM provider.

Authority: DESIGN §22.3 (module contract), §22.4 (dialect table, copied from
``C:\\git\\cc\\pretoolhook\\src\\LlmReview.ps1``), SPEC R-LLM-01/03/04.

These cases need no network and no mem0: they pin the *decision* the adapter makes
about a URL before any client is built. The wire behaviour (what actually goes over
the socket) is in ``tests/integration/test_llm_provider_wire.py``.

The ``base`` mapping is the shape ``mem0_local.load_config()`` returns on this PC
(embedder / llm / vector_store / history_db_path / version); it is written out here
rather than loaded from the stack so the assertions are about the transformation,
not about whatever happens to be in ``C:\\git\\ad-hoc\\mem0-install\\config.json``.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import llm_provider as lp
from mem0_adapter.config import ConfigError, load_config

CLOUD_ANTHROPIC = "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"


def stack_base() -> dict:
    """A faithful stand-in for ``mem0_local.load_config()``."""
    return {
        "embedder": {
            "provider": "openai",
            "config": {
                "model": "BAAI/bge-small-en-v1.5",
                "openai_base_url": "http://127.0.0.1:3030/v1",
                "embedding_dims": 384,
                "api_key": "sk-local",
            },
        },
        "llm": {
            "provider": "openai",
            "config": {
                "model": "deepseek-v4-flash",
                "openai_base_url": "http://127.0.0.1:3030/v1",
                "max_tokens": 2000,
                "temperature": 0.1,
                "api_key": "sk-local",
            },
        },
        "vector_store": {
            "provider": "qdrant",
            "config": {"host": "127.0.0.1", "port": 6333, "collection_name": "mem0",
                       "path": "/tmp/qdrant", "on_disk": True},
        },
        "history_db_path": "/tmp/history.db",
        "version": "v3",
    }


def make_cfg(tmp_path, *, llm=None, env=None):
    import json

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(json.dumps({"llm": llm or {}}), encoding="utf-8")
    return load_config(data_dir=data, env=env or {})


# ------------------------------------------------------------------ TC-LLM-01


@pytest.mark.parametrize("provider", ["stack", "local", "auto"])
def test_llm_01_stack_provider_returns_the_stack_config_unchanged(tmp_path, provider):
    """R-LLM-01: the default path must be *byte-identical* to today's stack config."""
    cfg = make_cfg(tmp_path, llm={"provider": provider})
    base = stack_base()
    out = lp.build_mem0_config(base, cfg)
    assert out == base, "the stack path disturbed the config"
    assert out is not base, "build_mem0_config must copy, not mutate the caller's dict"
    assert base == stack_base(), "build_mem0_config mutated the base it was given"


def test_llm_01b_stack_path_is_a_deep_copy(tmp_path):
    """Deep equality is not enough — a shared sub-dict would let later writes leak."""
    cfg = make_cfg(tmp_path, llm={"provider": "stack"})
    base = stack_base()
    out = lp.build_mem0_config(base, cfg)
    out["vector_store"]["config"]["collection_name"] = "mutated"
    assert base["vector_store"]["config"]["collection_name"] == "mem0"


# ------------------------------------------------------------------ TC-LLM-02


def test_llm_02_only_the_llm_section_changes(tmp_path):
    """R-LLM-02: embeddings and recall stay local — they must not be touched."""
    cfg = make_cfg(tmp_path, llm={
        "provider": "auto",
        "base_url": CLOUD_ANTHROPIC,
        "allow_cloud_egress": True,
        "model": "anthropic.claude-sonnet-4-5",
        "api_key": "k",
    })
    base = stack_base()
    out = lp.build_mem0_config(base, cfg)

    for section in ("embedder", "vector_store", "history_db_path", "version"):
        assert out[section] == base[section], f"{section} changed"
    assert out["llm"] != base["llm"]

    llm = out["llm"]
    assert llm["provider"] == "anthropic"
    conf = llm["config"]
    assert conf["model"] == "anthropic.claude-sonnet-4-5"
    assert conf["api_key"] == "k"
    assert conf["anthropic_base_url"] == "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"
    assert conf["max_tokens"] == cfg.llm["max_tokens"]
    assert conf["temperature"] == cfg.llm["temperature"]
    # §22.6: an unknown field is a 400 on the Messages endpoint.
    assert "seed" not in conf and "response_format" not in conf


def test_llm_02b_openai_section_shape(tmp_path):
    cfg = make_cfg(tmp_path, llm={
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
        "model": "deepseek-v4-flash", "api_key": "sk-local",
    })
    llm = lp.build_mem0_config(stack_base(), cfg)["llm"]
    assert llm["provider"] == "openai"
    assert llm["config"]["openai_base_url"] == "http://127.0.0.1:3030/v1"


def test_llm_02c_aws_bedrock_section_shape(tmp_path):
    cfg = make_cfg(tmp_path, llm={
        "provider": "aws_bedrock", "model": "anthropic.claude-sonnet-4-5",
        "aws_region": "us-east-1", "aws_profile": "corp",
        "allow_cloud_egress": True,
    })
    llm = lp.build_mem0_config(stack_base(), cfg)["llm"]
    assert llm["provider"] == "aws_bedrock"
    assert llm["config"]["aws_region"] == "us-east-1"
    assert llm["config"]["model"] == "anthropic.claude-sonnet-4-5"
    # SigV4 carries the credential; no api_key may be sent.
    assert "api_key" not in llm["config"]


# ------------------------------------------------------------------ TC-LLM-05


@pytest.mark.parametrize("given,expected", [
    ("https://host.example/anthropic", "https://host.example/anthropic"),
    ("https://host.example/anthropic/", "https://host.example/anthropic"),
    ("https://host.example/anthropic/v1", "https://host.example/anthropic"),
    ("https://host.example/anthropic/v1/messages", "https://host.example/anthropic"),
    ("https://host.example/anthropic/v1/messages/", "https://host.example/anthropic"),
])
def test_llm_05_normalize_base_url_trims_anthropic_forms(given, expected):
    """The SDK appends /v1/messages itself; a full endpoint URL must be trimmed."""
    assert lp.normalize_base_url(given, "anthropic") == expected


@pytest.mark.parametrize("given,expected", [
    ("http://127.0.0.1:3030", "http://127.0.0.1:3030/v1"),
    ("http://127.0.0.1:3030/", "http://127.0.0.1:3030/v1"),
    ("http://127.0.0.1:3030/v1", "http://127.0.0.1:3030/v1"),
])
def test_llm_05b_openai_base_always_ends_in_v1(given, expected):
    """The chat-completions SDK appends /chat/completions, so the base needs /v1."""
    assert lp.normalize_base_url(given, "openai") == expected


# ------------------------------------------------------------------ TC-LLM-06


def test_llm_06_explicit_key_wins_over_env_and_keyring(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_LLM_API_KEY", "from-env")
    monkeypatch.setattr(lp, "_keyring_key", lambda: "from-keyring")
    cfg = make_cfg(tmp_path, llm={"api_key": "explicit", "api_key_env": "MEM0_LLM_API_KEY"})
    assert lp.resolve_key(cfg) == "explicit"


def test_llm_06b_env_wins_over_keyring(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_LLM_API_KEY", "from-env")
    monkeypatch.setattr(lp, "_keyring_key", lambda: "from-keyring")
    cfg = make_cfg(tmp_path, llm={"api_key": "", "api_key_env": "MEM0_LLM_API_KEY"})
    assert lp.resolve_key(cfg) == "from-env"


def test_llm_06c_keyring_is_the_last_resort(tmp_path, monkeypatch):
    monkeypatch.delenv("MEM0_LLM_API_KEY", raising=False)
    monkeypatch.setattr(lp, "_keyring_key", lambda: "from-keyring")
    cfg = make_cfg(tmp_path, llm={"api_key": "", "api_key_env": "MEM0_LLM_API_KEY"})
    assert lp.resolve_key(cfg) == "from-keyring"


def test_llm_06d_no_key_anywhere_is_empty_with_a_warning(tmp_path, monkeypatch, capsys):
    """Gateway mode is allowed: an empty key must warn, never raise (§22.6 'only when a
    key is resolved')."""
    monkeypatch.delenv("MEM0_LLM_API_KEY", raising=False)
    monkeypatch.setattr(lp, "_keyring_key", lambda: "")
    cfg = make_cfg(tmp_path, llm={"api_key": "", "api_key_env": "MEM0_LLM_API_KEY"})
    assert lp.resolve_key(cfg) == ""
    err = capsys.readouterr().err
    assert "MEM0_LLM_API_KEY" in err, "the warning must name the variable it looked for"


def test_llm_06e_keyring_failure_is_not_fatal(tmp_path, monkeypatch):
    """No keyring backend on a machine is normal; it must degrade to env/empty."""
    monkeypatch.delenv("MEM0_LLM_API_KEY", raising=False)

    def boom():
        raise RuntimeError("no keyring backend available")

    monkeypatch.setattr(lp, "_keyring_key", boom)
    cfg = make_cfg(tmp_path, llm={"api_key": "", "api_key_env": "MEM0_LLM_API_KEY"})
    assert lp.resolve_key(cfg) == ""


# ------------------------------------------------------------------ TC-LLM-14


MATRIX = [
    # (base_url, provider, expected dialect)
    ("http://127.0.0.1:3030/v1", "auto", "openai"),
    ("http://127.0.0.1:3030", "auto", "openai"),
    ("https://gateway.example.com/v1", "auto", "openai"),
    ("https://gateway.example.com/openai/v1", "auto", "openai"),
    (CLOUD_ANTHROPIC, "auto", "anthropic"),
    ("https://host.example/anthropic/v1", "auto", "anthropic"),
    ("https://host.example/anthropic/v1/messages", "auto", "anthropic"),
    ("https://api.anthropic.com", "auto", "anthropic"),
    ("https://api.anthropic.com/v1", "auto", "anthropic"),
    ("", "auto", "stack"),
    ("", "local", "stack"),
    ("", "stack", "stack"),
]


@pytest.mark.parametrize("url,provider,expected", MATRIX)
def test_llm_14_select_provider_matrix(tmp_path, url, provider, expected):
    """§22.4 — one switch for both URL types, copied from the reference client."""
    cfg = make_cfg(tmp_path, llm={"provider": provider, "base_url": url,
                                  "allow_cloud_egress": True})
    assert lp.select_provider(cfg) == expected


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:3030/v1",
    CLOUD_ANTHROPIC,
    "https://host.example/anthropic/v1/messages",
    "https://api.anthropic.com",
    "",
])
@pytest.mark.parametrize("explicit", ["openai", "anthropic", "aws_bedrock", "stack"])
def test_llm_14b_explicit_provider_overrides_detection(tmp_path, url, explicit):
    cfg = make_cfg(tmp_path, llm={"provider": explicit, "base_url": url,
                                  "allow_cloud_egress": True,
                                  "model": "anthropic.claude-sonnet-4-5",
                                  "aws_region": "us-east-1"})
    assert lp.select_provider(cfg) == explicit


@pytest.mark.parametrize("url,expected", [
    # The reference client's own examples, kept verbatim so a drift here is visible.
    ("http://127.0.0.1:3030/v1", "openai"),
    ("http://localhost:3030/v1", "openai"),
    ("https://bedrock-runtime.us-east-1.amazonaws.com/anthropic", "anthropic"),
    ("https://bedrock-runtime.us-east-1.amazonaws.com/anthropic/v1/messages", "anthropic"),
    ("https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1", "openai"),
])
def test_llm_14c_reference_urls(url, expected):
    """§22.4 exists so the adapter accepts exactly the URLs LlmReview.ps1 accepts."""
    assert lp.select_dialect(url) == expected


def test_llm_14e_bedrock_openai_route_is_not_mistaken_for_anthropic(tmp_path):
    """The same host serves both routes; only the path may decide the dialect."""
    cfg = make_cfg(tmp_path, llm={
        "provider": "auto",
        "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        "allow_cloud_egress": True, "model": "gpt-5-mini",
    })
    assert lp.select_provider(cfg) == "openai"
    llm = lp.build_mem0_config(stack_base(), cfg)["llm"]
    assert llm["provider"] == "openai"
    assert llm["config"]["openai_base_url"] == \
        "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"


# ---------------------------------------------------------------------------
# G3 (patch doc §7): the module must import with ONLY ``adapter`` on PYTHONPATH.
#
# Every other test file in this repo puts ``adapter\core`` on sys.path itself, so
# a module-level ``from memory_core import ...`` looks fine under pytest and then
# raises ModuleNotFoundError in a plain shell running the documented command:
#   $env:PYTHONPATH = 'C:\git\mem0-companion\adapter'
#   python -m mem0_adapter doctor --llm
# A subprocess with a controlled PYTHONPATH is the only way to pin this.
# ---------------------------------------------------------------------------

IMPORT_PROBE = (
    "import sys; sys.path = [p for p in sys.path if 'core' not in p]; "
    "import mem0_adapter.llm_provider as lp; "
    "from mem0_adapter.config import load_config_safe; "
    "print('import-ok'); "
    "print('redact:', lp.redact_before_egress("
    "[{'role':'user','content':'key sk-abcdefghijklmnopqrstuvwxyz123456'}], "
    "load_config_safe())[0]['content'][:20])"
)


@pytest.mark.parametrize("as_module", [True, False])
def test_llm_16_module_imports_without_core_on_path(tmp_path, as_module):
    """DESIGN §1.4 lazy-import rule: importing the adapter must not require
    ``adapter\\core`` to be on PYTHONPATH (patch doc gap G3)."""
    import subprocess

    adapter = str(ROOT / "adapter")
    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    env["PYTHONPATH"] = adapter
    target = (
        [sys.executable, "-m", "mem0_adapter.llm_provider"]
        if as_module
        else [sys.executable, "-c", IMPORT_PROBE]
    )
    proc = subprocess.run(
        target, capture_output=True, text=True, env=env, timeout=120
    )
    if as_module:
        # `python -m mem0_adapter.llm_provider` is the doctor CLI entry point; it
        # must not die at import time. Exit code may be non-zero (no --llm probe
        # target configured), but a traceback means the import itself failed.
        assert "ModuleNotFoundError" not in proc.stderr, proc.stderr[-800:]
        assert "Traceback" not in proc.stderr, proc.stderr[-800:]
    else:
        assert proc.returncode == 0, proc.stderr[-800:]
        assert "import-ok" in proc.stdout
        # redaction still works after the lazy import
        assert "sk-abc" not in proc.stdout


# ---------------------------------------------------------------------------
# F6 (2026-12-11 handoff): stack-config decoupling + api_key_env validation.
# ---------------------------------------------------------------------------


def _write_stack_stub(root: Path, body: str) -> None:
    (root / "mem0_local.py").write_text(body, encoding="utf-8")


def test_f6_raising_stack_loader_still_builds_bedrock(tmp_path, monkeypatch, capsys):
    """FIX-DESIGN F6: a stack load_config() that raises must not block Bedrock."""
    from mem0_adapter import llm_provider, stack_config

    root = tmp_path / "stack"
    root.mkdir()
    _write_stack_stub(root, "def load_config(*a, **kw):\n    raise RuntimeError('check_llm')\n")
    (root / "config.json").write_text(
        '{"vector_store": {"provider": "qdrant", "config": {"host": "127.0.0.1", "port": 6333}}}',
        encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    cfg = make_cfg(tmp_path, llm={
        "provider": "aws_bedrock", "model": "anthropic.claude-sonnet-4-5",
        "aws_region": "us-east-1", "allow_cloud_egress": True})
    monkeypatch.setattr(cfg, "mem0_install", str(root))
    monkeypatch.setattr(cfg, "mem0_factory", "mem0_local:get_memory", raising=False)
    stack_config._warned.clear()
    import sys

    sys.modules.pop("mem0_local", None)
    try:
        base = llm_provider._stack_base(cfg)  # must not raise
        out = llm_provider.build_mem0_config(base, cfg)
        assert out["llm"]["provider"] == "aws_bedrock"
        assert base["vector_store"]["config"]["host"] == "127.0.0.1"
        assert "stack load_config() failed" in capsys.readouterr().err
    finally:
        sys.modules.pop("mem0_local", None)


def test_f6_sys_exit_loader_is_caught(tmp_path, monkeypatch):
    """A loader calling sys.exit raises BaseException - still must not kill the hook."""
    import sys

    from mem0_adapter import llm_provider, stack_config

    root = tmp_path / "exitstack"
    root.mkdir()
    _write_stack_stub(root, "import sys\ndef load_config(*a, **kw):\n    sys.exit(3)\n")
    monkeypatch.syspath_prepend(str(root))
    cfg = make_cfg(tmp_path, llm={"provider": "aws_bedrock",
                                  "model": "anthropic.claude-sonnet-4-5",
                                  "aws_region": "us-east-1",
                                  "allow_cloud_egress": True})
    monkeypatch.setattr(cfg, "mem0_install", str(root / "missing"))
    monkeypatch.setattr(cfg, "mem0_factory", "mem0_local:get_memory", raising=False)
    monkeypatch.setitem(cfg._raw, "stack_topology",
                        {"host": "127.0.0.1", "port": 6333})
    stack_config._warned.clear()
    sys.modules.pop("mem0_local", None)
    try:
        base = llm_provider._stack_base(cfg)
        assert base["vector_store"]["config"]["port"] == 6333
    finally:
        sys.modules.pop("mem0_local", None)


@pytest.mark.parametrize("bad", ["sk-abc123def456", "m0-abcdef", "MY KEY", "1KEY"])
def test_f6_invalid_api_key_env_rejected_without_echo(tmp_path, bad):
    """S607/S608 unit: ConfigError names the problem, never echoes the value."""
    from mem0_adapter.config import load_config

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(
        json.dumps({"llm": {"api_key_env": bad}}), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=data, env={})
    assert "environment variable" in str(exc.value)
    assert bad.strip() not in str(exc.value)


def test_f6_resolve_key_ignores_token_shaped_name(tmp_path, monkeypatch):
    """A config that already holds a value in api_key_env yields no key, no echo."""
    from mem0_adapter import llm_provider

    monkeypatch.setattr(llm_provider, "_keyring_key", lambda: "")
    cfg = make_cfg(tmp_path, llm={"api_key": ""})
    monkeypatch.setitem(cfg.llm, "api_key_env", "sk-live-token-123")
    assert llm_provider.resolve_key(cfg) == ""


def test_f6_base_config_none_uses_topology(tmp_path):
    """llm.base_config=none never touches the stack; topology builds the template."""
    from mem0_adapter import llm_provider

    cfg = make_cfg(tmp_path, llm={"provider": "anthropic", "base_url": "https://api.anthropic.com",
                                  "model": "claude-x", "allow_cloud_egress": True,
                                  "base_config": "none"})
    cfg._raw["stack_topology"] = {"host": "10.1.2.3", "port": 7000,
                                  "collection": "mem0x", "embed_model": "bge", "dims": 512}
    base = llm_provider._stack_base(cfg)
    vs = base["vector_store"]["config"]
    assert vs["host"] == "10.1.2.3" and vs["port"] == 7000
    assert vs["collection_name"] == "mem0x"
    assert base["embedder"]["config"]["model"] == "bge"


def test_f6_base_config_explicit_path_bom_and_env(tmp_path, monkeypatch):
    """Explicit path: utf-8-sig BOM tolerated, ${ENV} expanded, relative to data_dir."""
    from mem0_adapter import llm_provider

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("S603_HOST", "10.9.8.7")
    body = ('{"vector_store": {"provider": "qdrant", "config": '
            '{"host": "${S603_HOST}", "port": 6333}}}')
    (data / "base.json").write_text("\ufeff" + body, encoding="utf-8")
    cfg = make_cfg(tmp_path, llm={"provider": "anthropic", "base_url": "https://api.anthropic.com",
                                  "model": "claude-x", "allow_cloud_egress": True,
                                  "base_config": "base.json"})
    base = llm_provider._stack_base(cfg)
    assert base["vector_store"]["config"]["host"] == "10.9.8.7"
