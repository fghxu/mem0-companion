"""TC-LLM-07/08/09/10/11/13/15 + TC-NET-07 — what actually crosses the socket.

Authority: DESIGN §22.5/§22.6 (transport contracts), §22.9 (failure mapping),
§22.11 (doctor), §22.12 (the loopback fake), SPEC R-LLM-05/06/07/08/10.

Everything here talks to ``tests/fixtures/fake_anthropic.py`` on 127.0.0.1. No test
may reach AWS or any other host; the ``egress_spy``-style socket guard in
``test_no_cloud_runtime.py`` is the same idea applied to a whole extraction run.
"""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core", ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from fixtures.fake_anthropic import FakeLLMServer  # noqa: E402
from mem0_adapter import llm_provider as lp  # noqa: E402
from mem0_adapter.config import load_config  # noqa: E402

pytestmark = pytest.mark.integration

STACK = Path(r"C:\git\ad-hoc\mem0-install")


def stack_available() -> bool:
    """The wire tests need mem0 (from the stack venv) to build the real client."""
    sys.path.insert(0, str(STACK))
    sys.path.insert(0, str(STACK / ".venv" / "lib" / "site-packages"))
    try:
        import mem0  # noqa: F401
        return True
    except ImportError:
        return False


needs_mem0 = pytest.mark.skipif(
    not stack_available(),
    reason="mem0 (stack venv) is required to build the provider client",
)


def make_cfg(tmp_path, *, llm=None):
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(json.dumps({"llm": llm or {}}), encoding="utf-8")
    return load_config(data_dir=data, env={})


@pytest.fixture
def cfg_factory(tmp_path):
    """Fresh config per call so the provider cache in llm_provider stays honest."""
    lp.reset_memory_factory_for_tests()
    counter = {"n": 0}

    def build(**kwargs):
        counter["n"] += 1
        return make_cfg(tmp_path / f"cfg{counter['n']}", **kwargs)

    yield build
    lp.reset_memory_factory_for_tests()


# --------------------------------------------------------------- TC-LLM-08


@needs_mem0
def test_llm_08_anthropic_wire_contract(cfg_factory):
    """§22.6: x-api-key + anthropic-version, top-level system, no seed/response_format."""
    with FakeLLMServer() as server:
        cfg = cfg_factory(llm={
            "provider": "auto",
            "base_url": server.url("anthropic"),
            "model": "claude-sonnet-4-5",
            "api_key": "sk-test-12345",
        })
        llm = lp.build_llm(cfg)
        reply = llm.generate_response(
            [{"role": "system", "content": "Extract memories."},
             {"role": "user", "content": "We chose Postgres 16."}],
            response_format={"type": "json_object"},
        )
        assert json.loads(reply) == {"memory": []}
        assert server.violations == [], server.violations

        rec = server.last()
        assert rec.path == "/anthropic/v1/messages"
        assert rec.headers["anthropic-version"] == "2023-06-01"
        assert rec.headers["x-api-key"] == "sk-test-12345"
        assert "authorization" not in rec.headers
        assert isinstance(rec.body["max_tokens"], int)
        assert isinstance(rec.body["system"], str) and rec.body["system"]
        assert [m["role"] for m in rec.body["messages"]] == ["user"]
        assert "seed" not in rec.body
        assert "response_format" not in rec.body


@needs_mem0
def test_llm_08b_no_key_configured_sends_no_authorization(cfg_factory):
    """§22.6: the x-api-key header is sent 'only when a key is resolved'."""
    with FakeLLMServer() as server:
        cfg = cfg_factory(llm={
            "provider": "anthropic", "base_url": server.url("anthropic-bare"),
            "model": "claude-sonnet-4-5", "api_key": "", "api_key_env": "MEM0_TEST_NO_KEY",
        })
        llm = lp.build_llm(cfg)
        llm.generate_response([{"role": "user", "content": "hi"}])
        assert server.violations == [], server.violations


# --------------------------------------------------------------- TC-LLM-15


@needs_mem0
def test_llm_15_openai_wire_contract(cfg_factory):
    """§22.5: POST /v1/chat/completions, Bearer auth, reply from choices[0]."""
    with FakeLLMServer() as server:
        cfg = cfg_factory(llm={
            "provider": "openai",
            "base_url": server.origin,  # deliberately without /v1
            "model": "deepseek-v4-flash",
            "api_key": "sk-local",
        })
        llm = lp.build_llm(cfg)
        reply = llm.generate_response([{"role": "user", "content": "hi"}])
        assert json.loads(reply) == {"memory": []}, \
            "the reply must come from choices[0].message.content"
        assert server.violations == [], server.violations
        assert server.paths() == ["/v1/chat/completions"], \
            "a bare host:port must be normalised to /v1"
        rec = server.last()
        assert rec.headers["authorization"] == "Bearer sk-local"
        assert rec.body["model"] == "deepseek-v4-flash"
        assert "messages" in rec.body


# --------------------------------------------------------------- TC-LLM-07


@needs_mem0
def test_llm_07_redaction_applied_before_egress(cfg_factory, tmp_path, monkeypatch):
    """R-LLM-07: neither the secret nor the home path may reach the wire."""
    home = str(Path.home())
    secret = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234"
    with FakeLLMServer() as server:
        cfg = cfg_factory(llm={
            "provider": "anthropic", "base_url": server.url("anthropic-bare"),
            "model": "claude-sonnet-4-5", "api_key": "sk-test-12345",
        })
        messages = [
            {"role": "system", "content": "Extract memories."},
            {"role": "user", "content": f"My key is {secret} and my files are under "
                                        f"{home}\\secrets\\notes.txt"},
        ]
        cleaned = lp.redact_before_egress(messages, cfg)
        assert secret not in cleaned[1]["content"]
        assert home not in cleaned[1]["content"]
        assert "[REDACTED]" in cleaned[1]["content"]
        assert "~" in cleaned[1]["content"]

        # And the same redaction is what the capture path sends.
        from mem0_adapter import capture

        seen = {}

        class FakeMem:
            def add(self, messages, **kwargs):
                seen["messages"] = messages
                return {"results": []}

        lp.set_memory_factory_for_tests(lambda: FakeMem())
        sid = "sess-llm07"
        sdir = tmp_path / "session-state" / sid
        sdir.mkdir(parents=True, exist_ok=True)
        events = [
            {"type": "session.start",
             "data": {"sessionId": sid, "startTime": "2026-01-02T00:00:00Z",
                      "selectedModel": "gpt", "producer": "vscode-copilot-migration",
                      "context": {"cwd": "C:/proj"}}},
            {"type": "user.message",
             "data": {"content": f"my api key is {secret}, home {home}\\proj"}},
        ]
        (sdir / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        res = capture.capture_session(
            sid, reason="stop", cfg=cfg,
            hook_input={"session_id": sid, "cwd": "C:/proj",
                        "transcript_path": str(sdir / "events.jsonl")},
        )
        assert res["status"] in ("semantic-succeeded", "skipped", "error"), res
        body = json.dumps(seen.get("messages", []), ensure_ascii=False)
        assert secret not in body, "a secret reached the extraction call"
        assert home not in body, "the home path reached the extraction call"
    monkeypatch.undo()


# --------------------------------------------------------------- TC-LLM-09


@needs_mem0
def test_llm_09_doctor_reports_the_round_trip(cfg_factory):
    """R-LLM-08: dialect, model, host, auth, latency, usage, result."""
    with FakeLLMServer() as server:
        server.set_reply_text("ok")
        cfg = cfg_factory(llm={
            "provider": "auto", "base_url": server.url("anthropic"),
            "model": "claude-sonnet-4-5", "api_key": "sk-test-12345",
        })
        report = lp.doctor(cfg)
        text = lp.format_doctor(report)
        assert report["result"] == "ok", text
        assert report["dialect"] == "anthropic-messages"
        assert report["model"] == "claude-sonnet-4-5"
        assert report["host"] == f"127.0.0.1:{server.port}"
        assert report["auth"] == "x-api-key"
        assert isinstance(report["latency_ms"], int)
        assert report["usage"].get("input") and report["usage"].get("output")
        assert "sk-test-12345" not in text, "the doctor must never print the key"
        assert server.violations == [], server.violations


def test_llm_09b_doctor_never_raises_on_a_dead_endpoint(tmp_path):
    """A stopped server is a report, not a traceback (R-LLM-08)."""
    cfg = make_cfg(tmp_path, llm={
        "provider": "anthropic", "base_url": "http://127.0.0.1:9/anthropic",
        "model": "claude-sonnet-4-5", "api_key": "k", "timeout_ms": 2000,
        "max_retries": 0,
    })
    report = lp.doctor(cfg)
    assert report["result"] == "error"
    assert report["error_class"] in ("network", "timeout", "bad-request"), report


# --------------------------------------------------------------- TC-LLM-10


@needs_mem0
def test_llm_10_auth_failure_is_not_retried(cfg_factory):
    """R-LLM-06: 401 → llm-auth, exactly one attempt (no retry storm)."""
    with FakeLLMServer() as server:
        server.queue_status(401, times=5)
        cfg = cfg_factory(llm={
            "provider": "anthropic", "base_url": server.url("anthropic-bare"),
            "model": "claude-sonnet-4-5", "api_key": "bad", "max_retries": 0,
        })
        llm = lp.build_llm(cfg)
        with pytest.raises(Exception) as exc:
            llm.generate_response([{"role": "user", "content": "hi"}])
        assert len(server.requests) == 1, "401 must not be retried"
        assert lp.map_error(exc.value) == "llm-auth"


@needs_mem0
def test_llm_10b_throttle_is_retried_up_to_max_retries(cfg_factory):
    """R-LLM-06: 429 → llm-throttled, bounded by llm.max_retries, then error."""
    with FakeLLMServer() as server:
        server.queue_status(429, times=10)
        cfg = cfg_factory(llm={
            "provider": "anthropic", "base_url": server.url("anthropic-bare"),
            "model": "claude-sonnet-4-5", "api_key": "k", "max_retries": 1,
        })
        llm = lp.build_llm(cfg)
        with pytest.raises(Exception) as exc:
            llm.generate_response([{"role": "user", "content": "hi"}])
        attempts = len(server.requests)
        assert attempts == 2, f"expected 1 try + 1 retry, got {attempts}"
        assert lp.map_error(exc.value) == "llm-throttled"


def test_llm_10c_map_error_matrix(tmp_path):
    """§22.9 reason codes for the exception shapes mem0 actually raises."""
    cases = [
        (RuntimeError("Error code: 401 - Incorrect API key provided."), "llm-auth"),
        (RuntimeError("Error code: 403 - forbidden"), "llm-auth"),
        (RuntimeError("Error code: 429 - rate limit exceeded"), "llm-throttled"),
        (RuntimeError("Request timed out."), "llm-timeout"),
        (ConnectionError("[WinError 10061] No connection could be made"), "llm-unavailable"),
        (ImportError("The 'anthropic' library is required. Please install it using "
                     "'pip install anthropic'."), "llm-provider-missing"),
        (RuntimeError("LLM extraction failed: Error code: 401 - unauthorized"), "llm-auth"),
        (RuntimeError("something novel"), "llm-unavailable"),
    ]
    for exc, expected in cases:
        assert lp.map_error(exc) == expected, exc


# --------------------------------------------------------------- TC-LLM-11


@needs_mem0
def test_llm_11_missing_sdk_is_reported_and_nothing_is_lost(tmp_path, monkeypatch):
    """R-LLM-05: llm-provider-missing + the pip command in sync_log, cursor intact."""
    import builtins

    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "anthropic" or name.startswith("anthropic."):
            raise ImportError("The 'anthropic' library is required. Please install it "
                              "using 'pip install anthropic'.")
        return real_import(name, *args, **kwargs)

    # mem0 raises its mapped ImportError when the provider module is *loaded*, so a
    # previously imported copy must go too or the block would be a no-op.
    for name in [n for n in list(sys.modules)
                 if n == "anthropic" or n.startswith("anthropic.")
                 or n == "mem0.llms.anthropic"]:
        sys.modules.pop(name, None)

    with FakeLLMServer() as server:
        cfg = make_cfg(tmp_path, llm={
            "provider": "anthropic", "base_url": server.url("anthropic-bare"),
            "model": "claude-sonnet-4-5", "api_key": "k",
        })
        sid = "sess-llm11"
        sdir = tmp_path / "session-state" / sid
        sdir.mkdir(parents=True, exist_ok=True)
        events = [
            {"type": "session.start",
             "data": {"sessionId": sid, "startTime": "2026-01-02T00:00:00Z",
                      "selectedModel": "gpt", "producer": "vscode-copilot-migration",
                      "context": {"cwd": "C:/proj"}}},
            {"type": "user.message", "data": {"content": "A durable fact."}},
        ]
        (sdir / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

        monkeypatch.setattr(builtins, "__import__", blocked)
        from mem0_adapter import capture
        from mem0_adapter.provenance import open_registry

        res = capture.capture_session(
            sid, reason="stop", cfg=cfg,
            hook_input={"session_id": sid, "cwd": "C:/proj",
                        "transcript_path": str(sdir / "events.jsonl")},
        )

    assert res["status"] == "error", res
    assert "llm-provider-missing" in res["reason"], res
    reg = open_registry(cfg)
    try:
        row = reg.get_session(cfg.machine_id, sid)
        assert row is not None and (row["cursor"] or 0) == 0, \
            "the cursor must not advance when extraction failed"
    finally:
        reg.close()

    import sqlite3

    con = sqlite3.connect(str(cfg.registry_path))
    try:
        logs = con.execute("SELECT kind, detail FROM sync_log ORDER BY id").fetchall()
    finally:
        con.close()
    detail = json.dumps(logs, ensure_ascii=False)
    assert "llm-provider-missing" in detail, detail
    assert "pip install anthropic" in detail, detail
    archive = Path(cfg.data_dir) / "archive" / cfg.machine_id / sid / "events.jsonl"
    assert archive.is_file() and archive.stat().st_size > 0, "the archive must survive"


# --------------------------------------------------------------- TC-LLM-13


@needs_mem0
def test_llm_13_recall_is_provider_independent(cfg_factory, tmp_path):
    """R-LLM-01: the extraction provider must not change what recall returns.

    Recall never goes through the provider (it is fastembed + Qdrant REST), so the
    proof is that the *same* corpus and query return the same top-5 while the
    configured extraction provider changes from the stack to a stub Bedrock route.
    """
    pytest.importorskip("requests")
    corpus = [
        "The build uses pnpm workspaces across all packages.",
        "Redis is the cache layer chosen for the sessions service.",
        "The retry policy backs off exponentially with a five second cap.",
        "Kafka handles the event stream between the ingest and analytics services.",
        "Auth tokens are stored in an httpOnly cookie, never in localStorage.",
        "The team decided to defer the GraphQL migration to the next quarter.",
    ]
    scope = f"smoke-test-llm13-{abs(hash(str(tmp_path))) % 10**8}"
    from mem0_adapter import local_swap
    from mem0_adapter import recall

    stack = local_swap.memory()
    cfg = cfg_factory()
    topo = recall.load_topology(cfg)
    searcher = recall.Searcher(topology=topo)
    try:
        for text in corpus:
            stack.add([{"role": "user", "content": text}], user_id=scope, infer=False,
                      metadata={"origin": "live"})
        query = "what cache and messaging systems did we pick"
        filters = {"user_id": scope}
        with_stack = [m["id"] for m in
                      searcher.search(query, filters=filters, limit=5, threshold=0.1)]

        # Point the *extraction* provider at a stub Bedrock-style route and search again.
        stub = cfg_factory(llm={
            "provider": "auto",
            "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic",
            "model": "anthropic.claude-sonnet-4-5", "allow_cloud_egress": True,
        })
        assert lp.select_provider(stub) == "anthropic"
        stub_topo = recall.load_topology(stub)
        assert stub_topo == topo, "the search topology must not depend on the provider"
        with_stub = [m["id"] for m in
                     searcher.search(query, filters=filters, limit=5, threshold=0.1)]

        assert with_stack, "the corpus did not come back"
        assert with_stack == with_stub
    finally:
        try:
            stack.delete_all(user_id=scope)
        except Exception:
            pass


# --------------------------------------------------------------- TC-NET-07


class _SocketSpy:
    """Record every AF_INET connect so an egress can be proven absent."""

    def __init__(self):
        self.targets: list[tuple[str, int]] = []
        self._real = socket.socket.connect

    def __enter__(self):
        spy = self

        def patched(sock, address, *args, **kwargs):
            try:
                if getattr(sock, "family", None) == socket.AF_INET:
                    spy.targets.append((address[0], address[1]))
            except Exception:
                pass
            return spy._real(sock, address, *args, **kwargs)

        socket.socket.connect = patched
        return self

    def __exit__(self, *exc):
        socket.socket.connect = self._real

    def non_loopback(self) -> list[tuple[str, int]]:
        return [t for t in self.targets
                if not str(t[0]).startswith(("127.", "::1", "localhost"))]


def test_net_07_stack_extraction_opens_no_non_loopback_socket(tmp_path):
    """R-LLM-03: with the stack provider, an extraction run touches no remote host."""
    from mem0_adapter import capture

    cfg = make_cfg(tmp_path, llm={"provider": "stack"})
    sid = "sess-net07"
    sdir = tmp_path / "session-state" / sid
    sdir.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "session.start",
         "data": {"sessionId": sid, "startTime": "2026-01-02T00:00:00Z",
                  "selectedModel": "gpt", "producer": "vscode-copilot-migration",
                  "context": {"cwd": "C:/proj"}}},
        {"type": "user.message", "data": {"content": "We chose Postgres 16."}},
        {"type": "assistant.message", "data": {"content": "Noted."}},
    ]
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    seen: list[list[dict]] = []

    class FakeMem:
        def add(self, messages, **kwargs):
            seen.append(messages)
            return {"results": []}

    lp.set_memory_factory_for_tests(lambda: FakeMem())
    try:
        with _SocketSpy() as spy:
            res = capture.capture_session(
                sid, reason="stop", cfg=cfg,
                hook_input={"session_id": sid, "cwd": "C:/proj",
                            "transcript_path": str(sdir / "events.jsonl")},
            )
    finally:
        lp.reset_memory_factory_for_tests()

    assert res["status"] in ("semantic-succeeded", "skipped"), res
    assert seen, "the extraction call did not happen"
    assert spy.non_loopback() == [], f"egress during a stack run: {spy.non_loopback()}"
