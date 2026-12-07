"""Scripted loopback HTTP fixtures for Chat Completions transport tests."""

from __future__ import annotations

import json
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self


@dataclass(frozen=True)
class MockResponse:
    """A response body or a sequence of SSE data events.

    Each SSE item is a JSON envelope or one raw payload line, optionally
    prefixed with ``data:``. The server appends ``[DONE]``. ``delay_sec``
    precedes the headers and ``chunk_delay_sec`` spaces the SSE events.
    """

    status: int = 200
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    delay_sec: float = 0.0
    sse_chunks: list[Mapping[str, object] | str] | None = None
    chunk_delay_sec: float = 0.0

    @classmethod
    def from_json(
        cls,
        payload: Mapping[str, object],
        *,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        delay_sec: float = 0.0,
    ) -> Self:
        """Encode a JSON response, optionally delayed before sending headers."""
        response_headers = {"Content-Type": "application/json"}
        if headers is not None:
            response_headers.update(headers)
        return cls(
            status=status,
            body=json.dumps(dict(payload)).encode("utf-8"),
            headers=response_headers,
            delay_sec=delay_sec,
        )


@dataclass
class RecordedRequest:
    """Raw and parsed request data. The disconnect flag is final after ``wait``."""

    path: str
    headers: dict[str, str]
    body: bytes
    json_body: object = field(init=False)
    client_disconnected: bool = field(default=False, init=False)
    _finished: threading.Event = field(default_factory=threading.Event, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        try:
            self.json_body = json.loads(self.body)
        except (ValueError, RecursionError):
            self.json_body = None

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the response script to end and the disconnect flag to settle."""
        return self._finished.wait(timeout)


class MockChatCompletionsServer:
    """Serve FIFO responses to completion POSTs and record each request on arrival.

    Append ``/chat/completions`` or ``/v1/chat/completions`` to ``base_url``.
    A request past the end of the script receives HTTP 503.
    """

    def __init__(self, responses: Iterable[MockResponse]) -> None:
        self._responses = deque(responses)
        self.requests: list[RecordedRequest] = []

    @property
    def base_url(self) -> str:
        """Return the active loopback URL with the ephemeral port."""
        return f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> Self:
        fixture = self
        lock = threading.Lock()
        stopping = self._stopping = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if self.path not in ("/chat/completions", "/v1/chat/completions"):
                    self.send_error(404)
                    return
                content_length = int(self.headers.get("Content-Length", "0"))
                request = RecordedRequest(self.path, dict(self.headers.items()), self.rfile.read(content_length))
                with lock:
                    fixture.requests.append(request)
                    response = fixture._responses.popleft() if fixture._responses else None
                try:
                    if response is None:
                        self.send_error(503, "No scripted response remains")
                    else:
                        self._send_script(response, request)
                except ConnectionError:
                    request.client_disconnected = True
                finally:
                    request._finished.set()

            def _wait_to_send(self, delay_sec: float, request: RecordedRequest) -> bool:
                deadline = time.monotonic() + delay_sec
                while not stopping.is_set():
                    # A peer FIN can arrive before writes begin failing. Peek
                    # for EOF without consuming incoming request data.
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        request.client_disconnected = True
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return True
                    stopping.wait(min(remaining, 0.01))
                return False

            def _send_script(self, response: MockResponse, request: RecordedRequest) -> None:
                if not self._wait_to_send(response.delay_sec, request):
                    return
                self.send_response(response.status)
                for key, value in response.headers.items():
                    self.send_header(key, value)
                if response.sse_chunks is None:
                    self.send_header("Content-Length", str(len(response.body)))
                    self.end_headers()
                    self.wfile.write(response.body)
                    return

                if not any(key.lower() == "content-type" for key in response.headers):
                    self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for index, chunk in enumerate((*response.sse_chunks, "[DONE]")):
                    if index and not self._wait_to_send(response.chunk_delay_sec, request):
                        return
                    payload = chunk.rstrip("\r\n") if isinstance(chunk, str) else json.dumps(dict(chunk))
                    line = payload if payload.startswith("data:") else f"data: {payload}"
                    self.wfile.write(f"{line}\n\n".encode("utf-8"))
                    self.wfile.flush()

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True,
        )
        try:
            self._thread.start()
        except RuntimeError:
            self._server.server_close()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stopping.set()
        self._server.shutdown()
        self._thread.join()
        self._server.server_close()
