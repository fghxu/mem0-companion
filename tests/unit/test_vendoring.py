"""TC-VEN-02/03/04/07/08 + TC-NET-02 — patch pipeline semantics on the vendored core.

Authority: DESIGN §4 (pipeline, exact patch blocks, audit), §5.1/§5.2/§5.9,
TEST-PLAN §2 (TC-VEN-*), §3 (TC-NET-02).
"""
import importlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CORE = REPO / "adapter" / "core"
ADAPTER = REPO / "adapter"
SYNC = REPO / "scripts" / "sync_core.py"

SWAP_BEGIN = "# --- BEGIN LOCAL-SWAP PATCH"
SWAP_END = "# --- END LOCAL-SWAP PATCH ---"
TEL_BEGIN = "# --- BEGIN LOCAL PATCH (mem0-companion): telemetry hard-disabled"
TEL_END = "# --- END LOCAL PATCH ---"


def run_sync(*args, cwd=REPO):
    return subprocess.run(
        [sys.executable, str(SYNC), *args],
        capture_output=True, text=True, cwd=str(cwd),
    )


@pytest.fixture(scope="module")
def vendored():
    """Ensure adapter/core exists and is synced before the module's tests run."""
    if not (CORE / "memory_core.py").exists():
        r = run_sync()
        assert r.returncode == 0, r.stdout + r.stderr
    return CORE


# ---------------------------------------------------------------- TC-VEN-02


def test_ven_02_patch_block_appended_exactly_once(vendored):
    text = (vendored / "memory_core.py").read_text(encoding="utf-8")
    assert text.count(SWAP_BEGIN) == 1
    assert text.count(SWAP_END) == 1
    assert text.count(TEL_BEGIN) == 0  # swap block belongs to memory_core only
    tel = (vendored / "telemetry.py").read_text(encoding="utf-8")
    assert tel.count(TEL_BEGIN) == 1 and tel.count(TEL_END) == 1
    # re-run sync -> still exactly one
    r = run_sync()
    assert r.returncode == 0, r.stdout + r.stderr
    again = (vendored / "memory_core.py").read_text(encoding="utf-8")
    assert again.count(SWAP_BEGIN) == 1 and again.count(SWAP_END) == 1
    tel2 = (vendored / "telemetry.py").read_text(encoding="utf-8")
    assert tel2.count(TEL_BEGIN) == 1 and tel2.count(TEL_END) == 1


def test_ven_02_patch_block_is_last_thing_in_memory_core(vendored):
    """The swap block must run at module end so all upstream names exist to rebind."""
    text = (vendored / "memory_core.py").read_text(encoding="utf-8")
    assert text.rstrip().endswith(SWAP_END)


# ---------------------------------------------------------------- TC-VEN-03


def test_ven_03_patched_bindings_visible(vendored):
    sys.path.insert(0, str(CORE))
    sys.path.insert(0, str(ADAPTER))
    try:
        memory_core = importlib.import_module("memory_core")
        assert memory_core.api_key() == "local-stack"
        assert memory_core.search_memories.__module__.startswith("mem0_adapter")
        assert memory_core.flush_session.__module__.startswith("mem0_adapter")
        assert memory_core._doctor_mem0_authentication.__module__.startswith("mem0_adapter")
        assert memory_core.forget_remote_repo.__module__.startswith("mem0_adapter")
        # UNIVERSAL-MEMORY-DESIGN §5: the patch block rebinds the scope constants
        assert memory_core.SEARCH_SCOPES[0] == "global"
        assert memory_core.DEFAULT_SEARCH_SCOPE == "global"
        assert memory_core._search_filters("frank", None, "global") == {"user_id": "frank"}
    finally:
        for p in (str(CORE), str(ADAPTER)):
            if p in sys.path:
                sys.path.remove(p)


# ---------------------------------------------------------------- TC-VEN-04


def test_ven_04_consumers_bind_patched_names(vendored):
    sys.path.insert(0, str(CORE))
    sys.path.insert(0, str(ADAPTER))
    try:
        memory_core = importlib.import_module("memory_core")
        hook_runner = importlib.import_module("hook_runner")
        assert hook_runner.search_memories is memory_core.search_memories
        assert hook_runner.api_key is memory_core.api_key
        # hook_runner drives flush through checkpoint_session -> patched global lookup
        assert memory_core.checkpoint_session.__globals__["flush_session"] is memory_core.flush_session
        mcp_server = importlib.import_module("mcp_server")
        assert mcp_server.search_memories is memory_core.search_memories
    finally:
        for p in (str(CORE), str(ADAPTER)):
            if p in sys.path:
                sys.path.remove(p)


# ---------------------------------------------------------------- TC-VEN-07


def _load_copy(tmp_path: Path, name: str, mutate=None):
    """Copy the vendored core into tmp_path, optionally mutate memory_core, import it."""
    for f in ("memory_core.py", "telemetry.py", "_harness_id.py"):
        shutil.copy2(CORE / f, tmp_path / f)
    mc = tmp_path / "memory_core.py"
    text = mc.read_text(encoding="utf-8")
    if mutate:
        text = mutate(text)
    mc.write_text(text, encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    sys.path.insert(0, str(ADAPTER))
    spec = importlib.util.spec_from_file_location("mc_copy", mc)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mc_copy"] = mod  # dataclass processing needs the module registered
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("mc_copy", None)
        sys.path.remove(str(tmp_path))
    return mod


def test_ven_07_missing_upstream_symbol_raises(tmp_path, vendored):
    from mem0_adapter.local_swap import LocalSwapError

    def drop_flush_session(text: str) -> str:
        start = text.index("def flush_session(")
        end = text.index("def checkpoint_session(")
        return text[:start] + text[end:]

    with pytest.raises(LocalSwapError) as exc:
        _load_copy(tmp_path, "memory_core", drop_flush_session)
    assert "flush_session" in str(exc.value)


@pytest.mark.parametrize("symbol", ["api_key", "search_memories", "_doctor_mem0_authentication", "forget_remote_repo"])
def test_ven_07_each_required_symbol_guarded(tmp_path, vendored, symbol):
    from mem0_adapter.local_swap import LocalSwapError

    def drop(text: str, symbol=symbol) -> str:
        marker = f"def {symbol}("
        start = text.index(marker)
        # cut until the next top-level def after it
        nxt = text.index("\ndef ", start + len(marker))
        return text[:start] + text[nxt + 1:]

    with pytest.raises(LocalSwapError) as exc:
        _load_copy(tmp_path, "memory_core", drop)
    assert symbol in str(exc.value)


def test_ven_07_apply_is_idempotent(vendored):
    from mem0_adapter.local_swap import apply

    sys.path.insert(0, str(CORE))
    sys.path.insert(0, str(ADAPTER))
    try:
        memory_core = importlib.import_module("memory_core")
    finally:
        for p in (str(CORE), str(ADAPTER)):
            if p in sys.path:
                sys.path.remove(p)
    before = dict(api_key=memory_core.api_key, flush=memory_core.flush_session)
    apply(memory_core.__dict__)
    apply(memory_core.__dict__)
    assert memory_core.api_key is before["api_key"]
    assert memory_core.flush_session is before["flush"]


# ---------------------------------------------------------------- TC-VEN-08


def test_ven_08_telemetry_hard_disabled(vendored, tmp_path, monkeypatch):
    sys.path.insert(0, str(CORE))
    sys.path.insert(0, str(ADAPTER))
    try:
        telemetry = importlib.import_module("telemetry")
        monkeypatch.delenv("MEM0_TELEMETRY", raising=False)
        assert telemetry.is_enabled() is False
        monkeypatch.setenv("MEM0_TELEMETRY", "true")
        assert telemetry.is_enabled() is False
        assert telemetry.POSTHOG_API_KEY == ""
        assert "127.0.0.1" in telemetry.POSTHOG_CAPTURE_URL
        assert "127.0.0.1" in telemetry.POSTHOG_BATCH_URL
        # record() must not create a spool file
        monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "tdata"))
        telemetry.record("flush", reason="unit-test")
        telemetry.flush()
        leftovers = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert not leftovers, f"telemetry wrote: {leftovers}"
    finally:
        for p in (str(CORE), str(ADAPTER)):
            if p in sys.path:
                sys.path.remove(p)


# ---------------------------------------------------------------- TC-NET-02


def test_net_02_real_api_key_ignored(monkeypatch):
    from mem0_adapter.local_swap import _local_api_key

    monkeypatch.setenv("MEM0_API_KEY", "m0-xyz")
    monkeypatch.setenv("PLUGIN_OPTION_API_KEY", "m0-abc")
    assert _local_api_key() == "local-stack"


def test_net_02_real_api_key_logs_warning(monkeypatch, capsys):
    from mem0_adapter import local_swap

    monkeypatch.setenv("MEM0_API_KEY", "m0-xyz")
    local_swap._local_api_key()
    out = capsys.readouterr()
    assert "MEM0_API_KEY" in (out.err + out.out)


# ---------------------------------------------------------------- manifest


def test_manifest_records_upstream_identity(vendored):
    manifest = json.loads((vendored / ".sync-manifest.json").read_text(encoding="utf-8"))
    assert manifest["upstream"] == r"C:\git\github\mem0-oss"
    assert manifest["source_dir"].endswith(r"integrations\agent-plugin-core\python")
    assert len(manifest["commit"]) == 40
    assert set(manifest["files"]) >= {
        "memory_core.py", "hook_runner.py", "flush_worker.py",
        "mcp_server.py", "memory_cli.py", "telemetry.py",
    }
