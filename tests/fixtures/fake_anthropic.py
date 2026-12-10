"""Loopback fake serving BOTH extraction dialects (DESIGN §22.12, TEST-PLAN §29).

Serves:
  POST /anthropic/v1/messages     -> Anthropic Messages dialect (asserts top-level
                                     ``system``, required ``max_tokens``, absence of
                                     ``seed``/``response_format``, ``anthropic-version``
                                     header, ``x-api-key`` and NO ``Authorization``)
  POST /v1/chat/completions       -> OpenAI chat-completions dialect (asserts
                                     ``Authorization: Bearer`` and the body shape)

A violating payload is *rejected* with 400 (the plan requires the fake to reject it, so
a wrong dialect fails loudly instead of being silently tolerated). Every request is
recorded so tests assert on the wire bytes rather than on a mock.

Status codes are scriptable (``queue_status(401)``) which is how TC-LLM-10 proves the
retry budget without any real provider. Nothing here can reach AWS: the server binds
127.0.0.1:0 and the client is pointed at it.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANTHROPIC_PATH = "/anthropic/v1/messages"
OPENAI_PATH = "/v1/chat/completions"

# Default reply: a valid mem0 extraction payload with no memories, so a capture run
# completes without inventing facts. Tests that need memories script their own body.
DEFAULT_MEMORY_JSON = {"memory": []}


class Recorded:
    """One request as it arrived on the wire."""

    def __init__(self, path: str, headers: dict, body: Any, violations: list[str]):
        self.path = path
        self.headers = headers
        self.body = body
        self.violations = violations

    @property
    def raw(self) -> str:
        return json.dumps(self.body, ensure_ascii=False)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Recorded {self.path} violations={self.violations}>"


class FakeLLMServer:
    """Threaded loopback server with a recorded request log and a scripted status queue."""

    def __init__(self, *, reply_text: str | None = None):
        self.requests: list[Recorded] = []
        self.violations: list[str] = []
        self._status_queue: list[int] = []
        self._lock = threading.Lock()
        self._reply_text = reply_text if reply_text is not None else json.dumps(DEFAULT_MEMORY_JSON)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.facade = self
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # -- lifecycle -----------------------------------------------------------
    def __enter__(self) -> "FakeLLMServer":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> "FakeLLMServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def url(self, dialect: str) -> str:
        """Base URL to hand to ``llm.base_url`` for a dialect (full endpoint form)."""
        if dialect == "anthropic":
            return f"{self.origin}/anthropic/v1/messages"
        if dialect == "anthropic-bare":
            return f"{self.origin}/anthropic"
        return f"{self.origin}/v1"

    # -- scripting -----------------------------------------------------------
    def queue_status(self, status: int, times: int = 1) -> None:
        with self._lock:
            self._status_queue.extend([int(status)] * max(1, times))

    def set_reply_text(self, text: str) -> None:
        self._reply_text = text

    def next_status(self) -> int | None:
        with self._lock:
            return self._status_queue.pop(0) if self._status_queue else None

    # -- recording -----------------------------------------------------------
    def record(self, rec: Recorded) -> None:
        self.requests.append(rec)
        self.violations.extend(rec.violations)

    def paths(self) -> list[str]:
        return [r.path for r in self.requests]

    def bodies(self) -> list[Any]:
        return [r.body for r in self.requests]

    def last(self) -> Recorded:
        return self.requests[-1]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # silence stderr noise
        return

    # -- verbs ---------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        self._send(200, {"ok": True})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            self._send(400, {"error": "body is not JSON"})
            return

        path = self.path.split("?")[0]
        headers = {k.lower(): v for k, v in self.headers.items()}
        if path == ANTHROPIC_PATH:
            violations = _check_anthropic(body, headers)
        elif path == OPENAI_PATH:
            violations = _check_openai(body, headers)
        else:
            self._send(404, {"error": f"unexpected path {path}"})
            return

        rec = Recorded(path, headers, body, violations)
        self.server.facade.record(rec)  # type: ignore[attr-defined]

        forced = self.server.facade.next_status()  # type: ignore[attr-defined]
        if forced is not None:
            self._send(forced, {"error": {"type": "forced", "status": forced}})
            return
        if violations:
            self._send(400, {"error": {"type": "invalid_request", "violations": violations}})
            return

        if path == ANTHROPIC_PATH:
            self._send(200, _anthropic_reply(self.server.facade._reply_text))  # type: ignore[attr-defined]
        else:
            self._send(200, _openai_reply(self.server.facade._reply_text))  # type: ignore[attr-defined]

    # -- plumbing ------------------------------------------------------------
    def _send(self, status: int, payload: Any) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# ----------------------------------------------------------------- wire contracts


def _check_anthropic(body: dict, headers: dict) -> list[str]:
    out: list[str] = []
    if "system" not in body:
        out.append("anthropic: missing top-level `system`")
    if not isinstance(body.get("max_tokens"), int):
        out.append("anthropic: `max_tokens` is required and must be an integer")
    if "seed" in body:
        out.append("anthropic: `seed` is not a Messages field (400 upstream)")
    if "response_format" in body:
        out.append("anthropic: `response_format` is not a Messages field (400 upstream)")
    if "temperature" in body and "top_p" in body:
        out.append("anthropic: temperature and top_p must not be sent together")
    if headers.get("anthropic-version") != "2023-06-01":
        out.append(f"anthropic: anthropic-version header is {headers.get('anthropic-version')!r}")
    if "x-api-key" not in headers:
        out.append("anthropic: x-api-key header missing")
    if "authorization" in headers:
        out.append("anthropic: Authorization header must not be sent")
    for msg in body.get("messages") or []:
        if msg.get("role") == "system":
            out.append("anthropic: system must be promoted out of `messages`")
    return out


def _check_openai(body: dict, headers: dict) -> list[str]:
    out: list[str] = []
    auth = headers.get("authorization") or ""
    if not auth.startswith("Bearer "):
        out.append(f"openai: Authorization header is {auth!r}, expected 'Bearer <key>'")
    if "messages" not in body:
        out.append("openai: missing `messages`")
    if "model" not in body:
        out.append("openai: missing `model`")
    if not isinstance(body.get("max_tokens"), int) and not isinstance(
        body.get("max_completion_tokens"), int
    ):
        out.append("openai: missing `max_tokens`")
    return out


def _anthropic_reply(text: str) -> dict:
    return {
        "id": "msg_fake_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 9, "output_tokens": 3},
        "stop_reason": "end_turn",
    }


def _openai_reply(text: str) -> dict:
    return {
        "id": "chatcmpl-fake-1",
        "object": "chat.completion",
        "model": "deepseek-v4-flash",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
    }
