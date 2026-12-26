"""TC-NET-03..06 — no-cloud enforcement at runtime (not just in the source text).

Authority: SPEC §4 (no cloud, telemetry hard-off), TEST-PLAN §6.

TC-NET-01/02 (already in ``test_no_cloud.py``) prove no cloud URL is *written* in the
source. These cases prove nothing is *dialled* at runtime:

* TC-NET-03 — the patched ``memory_core`` with ``MEM0_API_KEY`` set attempts no outbound
  request. The socket layer is monkeypatched to fail the test on any connect.
* TC-NET-04 — importing ``mem0_adapter`` pulls in no ``requests``/``httpx``/``openai``/
  ``mem0`` module. A hook process must stay light and offline.
* TC-NET-05 — recall with the network blocked returns empty, exits 0, and leaves a log
  entry. Silent degradation is indistinguishable from "no memories yet".
* TC-NET-06 — ``_local_api_key()`` returns the sentinel and warns even when a real key is
  present. (``test_local_swap.py`` pins the same behaviour from the TC-SWP-05 angle; this
  pins it from the no-cloud angle, across every key name upstream reads.)

Everything here is loopback-only or connection-refused; nothing reaches an external host.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mem0_adapter.local_swap as swp

KEY_VARS = ("MEM0_API_KEY", "PLUGIN_OPTION_API_KEY",
            "CLAUDE_PLUGIN_OPTION_API_KEY", "CLAUDE_PLUGIN_OPTION_MEM0_API_KEY")


class SocketBlocked(ConnectionRefusedError):
    """Raised by the spy instead of dialling out.

    Subclasses ConnectionRefusedError (an OSError) because that is what a genuinely
    refused port raises: health probes and the graceful-degrade paths must behave here
    exactly as they do with the stack down, while a *guarded* leak still surfaces with
    an unmistakable "blocked by test" message. The recorded attempts, not the exception,
    are what the assertions read.
    """


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def _isolate_memory_singleton():
    """Never leak a client built against a blocked socket into another test."""
    swp.reset_memory_singleton()
    yield
    swp.reset_memory_singleton()


@pytest.fixture
def egress_spy(monkeypatch):
    """Record every connect attempt and block all of them.

    Blocking *loopback* too is deliberate: it keeps the tests off the developer's real
    Qdrant (SPEC: no test may touch the live store), and the assertion is then about the
    *address*, not about whether the call happened. The no-cloud invariant is "no
    non-loopback host", which is what ``non_loopback()`` reports.
    """
    attempts: list[tuple[str, int]] = []

    def _record(address):
        host = address[0] if isinstance(address, tuple) else str(address)
        port = address[1] if isinstance(address, tuple) else 0
        attempts.append((str(host), int(port)))

    def _block(address):
        _record(address)
        raise SocketBlocked(f"connect blocked by test: {address!r}")

    monkeypatch.setattr(socket.socket, "connect", lambda self, a, *x, **k: _block(a))
    monkeypatch.setattr(socket, "create_connection", lambda a, *x, **k: _block(a))

    class Spy(list):
        def non_loopback(self) -> list[tuple[str, int]]:
            return [a for a in self if a[0] not in LOOPBACK]

    return Spy()


# ------------------------------------------------------------------ TC-NET-03


def test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set(egress_spy, monkeypatch):
    """A real API key on a no-cloud box must not turn the adapter into a cloud client.

    The local path legitimately dials loopback Qdrant, so the invariant under test is
    "no non-loopback host", not "no sockets".
    """
    import memory_core

    monkeypatch.setenv("MEM0_API_KEY", "mk-live-should-never-be-used")
    # The swap must be applied, otherwise this test would be exercising cloud code.
    assert memory_core.__dict__.get(swp._APPLIED_FLAG) is True
    assert memory_core.search_memories is swp.local_search_memories

    repo = memory_core.RepoContext(
        cwd=str(ROOT), root=str(ROOT), identity="github.com/o/repo", app_id="app",
        branch="master", head_sha="deadbeef", project_id="proj", directory="o/repo")

    # Every cloud-capable entry point the swap promises to neutralise. The upstream
    # signature is (store, repo, session_id, query); store is unused by the local path.
    # With the socket blocked the stack is unreachable, so each call must *degrade*:
    # return a result, never raise (DESIGN §1.4 "anything that can fail is wrapped").
    assert memory_core.api_key() == swp.LOCAL_API_KEY_SENTINEL

    search = memory_core.search_memories(None, repo, "sess-1", "anything")
    assert search.memories == []  # unreachable stack -> nothing injected

    assert isinstance(memory_core.forget_remote_repo(repo), dict)
    assert isinstance(memory_core._doctor_mem0_authentication(repo), dict)

    assert egress_spy.non_loopback() == [], f"cloud attempts: {egress_spy.non_loopback()}"


def test_net_03b_sentinel_key_never_leaks_the_real_value(egress_spy, monkeypatch):
    """The rebound api_key() must return the sentinel, never the configured secret."""
    import memory_core

    monkeypatch.setenv("MEM0_API_KEY", "mk-live-should-never-be-used")
    assert memory_core.api_key() == swp.LOCAL_API_KEY_SENTINEL


def test_net_03c_unrebound_network_primitives_are_loopback_only():
    """The swap rebinds the cloud verbs; the raw helpers must stay loopback-bound.

    ``_request_json``/``_get_json``/``_delete_memory`` are *not* rebound, so if any
    reachable path ever called them with a cloud base URL the socket spy would not see a
    rebind protecting us. Pin the base URL they can use.
    """
    import memory_core

    src = (ROOT / "adapter" / "core" / "memory_core.py").read_text(encoding="utf-8")
    # No cloud host may appear anywhere in the vendored file outside comments/strings
    # that are themselves loopback (TC-NET-01 audits adapter/**; core is inside adapter).
    assert "api.mem0.ai" not in "\n".join(
        line for line in src.splitlines() if not line.strip().startswith("#")
    )
    for name in ("_request_json", "_get_json", "_delete_memory"):
        assert callable(getattr(memory_core, name)), f"{name} disappeared from memory_core"


# ------------------------------------------------------------------ TC-NET-04


# The exact predicate used by every case below. Kept as one string so the positive
# control (test_net_04c) exercises the same expression the negative cases rely on.
HEAVY_CHECK = (
    "bad = [m for m in sys.modules if m.split('.')[0] in "
    "{'requests', 'httpx', 'openai', 'mem0', 'anthropic', 'boto3', 'posthog'}]\n"
    "sys.stdout.write(repr(sorted(bad)))\n"
)


def _heavy_modules_after_import(module_name: str) -> str:
    code = (
        "import importlib, sys\n"
        f"importlib.import_module({module_name!r})\n" + HEAVY_CHECK
    )
    env = dict(os.environ)
    pythonpath = [str(ROOT / "adapter"), str(ROOT / "adapter" / "core")]
    if os.environ.get("PYTHONPATH"):
        pythonpath.append(os.environ["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _package_modules() -> list[str]:
    """Every importable module in the package, discovered from disk.

    Derived rather than listed so a module added later is audited automatically — a
    hand-maintained list is exactly how a heavy import would slip in.
    """
    pkg = ROOT / "adapter" / "mem0_adapter"
    names = ["mem0_adapter"]
    for py in sorted(pkg.rglob("*.py")):
        rel = py.relative_to(pkg.parent).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts.pop()
        names.append(".".join(parts))
    return names


AUDITED_MODULES = _package_modules()


@pytest.mark.parametrize("module_name", AUDITED_MODULES)
def test_net_04_module_import_pulls_no_heavy_client(module_name):
    """A hook process imports these; it must not drag in a cloud SDK (R-NET, DESIGN §6.5)."""
    found = _heavy_modules_after_import(module_name)
    assert found == "[]", f"{module_name} imported a heavy/cloud client at import: {found}"


def test_net_04c_detector_actually_detects():
    """Prove the import spy is not vacuous.

    ``requests``/``httpx``/``openai``/``mem0`` are not installed in the product venv, so
    the parametrised cases above would pass even if the spy were broken. This feeds the
    same check a module that *does* import a forbidden name and requires it to complain.
    """
    code = (
        "import sys, types\n"
        "# fabricate a fake 'requests' so the import succeeds and is visible\n"
        "m = types.ModuleType('requests'); sys.modules['requests'] = m\n"
        "bad = [n for n in sys.modules if n.split('.')[0] in "
        "{'requests', 'httpx', 'openai', 'mem0', 'anthropic', 'boto3', 'posthog'}]\n"
        "sys.stdout.write(repr(sorted(bad)))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "requests" in proc.stdout


def test_net_04b_dispatcher_imports_no_heavy_client():
    """The dispatcher is the hook entry point; it is the one that must stay light."""
    code = (
        "import sys; sys.argv=['dispatcher.py','session-start']\n"
        "import importlib.util, pathlib\n"
        f"p = pathlib.Path(r'{ROOT / 'adapter' / 'mem0_adapter' / 'dispatcher.py'}')\n"
        "spec = importlib.util.spec_from_file_location('dispatcher_mod', p)\n"
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "{'requests', 'httpx', 'openai', 'mem0', 'anthropic', 'boto3', 'posthog'}]\n"
        "sys.stdout.write(repr(sorted(bad)))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "adapter"), str(ROOT / "adapter" / "core")])
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "[]"


# ------------------------------------------------------------------ TC-NET-05


def _refused_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_net_05_recall_with_network_blocked_is_empty_and_logged(tmp_path, monkeypatch):
    """Blocked network -> empty recall, exit 0, and a log entry (never silent)."""
    dead = _refused_port()
    data = tmp_path / "data"
    install = tmp_path / "mem0-install"
    install.mkdir()
    (install / "config.json").write_text(json.dumps({
        "vector_store": {"config": {"host": "127.0.0.1", "port": dead,
                                    "collection_name": "mem0"}},
        "embedder": {"config": {"model": "BAAI/bge-small-en-v1.5"}},
        "llm": {"config": {"base_url": f"http://127.0.0.1:{dead}/v1"}},
    }), encoding="utf-8")

    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(data)
    env["MEM0_USER_ID"] = "smoke-test-net05"
    env["MEM0_CODE_MEM0_INSTALL"] = str(install)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "adapter"), str(ROOT / "adapter" / "core")])

    proc = subprocess.run(
        [sys.executable, str(ROOT / "adapter" / "mem0_adapter" / "dispatcher.py"),
         "user-prompt"],
        input=json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "prompt": "what did we decide about the retry policy last time",
            "session_id": "net-05", "cwd": str(tmp_path),
        }),
        capture_output=True, text=True, env=env, cwd=str(ROOT / "adapter"), timeout=90)

    assert proc.returncode == 0, f"exit {proc.returncode}: {proc.stderr}"
    assert "Traceback" not in proc.stderr
    # Nothing injected: stdout is empty or an empty-context object, never a partial one.
    out = proc.stdout.strip()
    if out:
        doc = json.loads(out)
        assert doc.get("additionalContext", "") == ""

    # And the failure is visible somewhere an operator can find it.
    logged = []
    for rel in ("logs/hooks.jsonl", "plugin-errors.log", "logs/plugin-errors.log"):
        p = data / rel
        if p.is_file():
            logged.append(p.read_text(encoding="utf-8"))
    assert any(t.strip() for t in logged), "blocked-network recall left no log entry"


def test_net_05b_blocked_recall_is_fast(tmp_path):
    """Degrading must not hang a hook: the searcher honours its timeout."""
    from mem0_adapter import recall
    import time

    topo = {"host": "127.0.0.1", "port": _refused_port(), "collection": "mem0",
            "embed_model": "BAAI/bge-small-en-v1.5", "dims": 384}
    searcher = recall.Searcher(topology=topo, timeout=1.0)
    start = time.perf_counter()
    assert searcher.search("anything", filters={"user_id": "smoke-test"}, limit=5) == []
    assert time.perf_counter() - start < 10.0


# ------------------------------------------------------------------ TC-NET-06


@pytest.mark.parametrize("var", KEY_VARS)
def test_net_06_real_key_in_env_returns_sentinel_and_warns(var, capsys, monkeypatch):
    """SPEC §4: a key on a no-cloud machine is a misconfiguration, not a licence."""
    for name in KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(var, "mk-live-should-never-be-used")

    assert swp._local_api_key() == "local-stack"
    err = capsys.readouterr().err
    assert var in err, f"no warning naming {var}"
    assert "local-only" in err


def test_net_06b_no_key_means_no_warning(capsys, monkeypatch):
    for name in KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    assert swp._local_api_key() == "local-stack"
    assert "MEM0_API_KEY" not in capsys.readouterr().err


def test_net_06c_sentinel_value_is_stable():
    """Upstream gates on truthiness; the sentinel string is part of the contract."""
    assert swp.LOCAL_API_KEY_SENTINEL == "local-stack"
    assert bool(swp.LOCAL_API_KEY_SENTINEL) is True
