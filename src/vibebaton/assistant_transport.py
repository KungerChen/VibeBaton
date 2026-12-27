"""Shared contracts for the Studio assistant's isolated model transports."""

from __future__ import annotations

import atexit
import http.client
import json
import socket
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, NoReturn, NotRequired, TypedDict

from . import anthropic_messages, openai_responses, opencode_api
from .assistant_cli import run_read_only_cli as run_read_only_cli
from .quota_parser import parse_quota_signal
from .studio_settings import anthropic_workspace_headers


@dataclass(frozen=True)
class ToolCall:
    """A provider call ID, function name and assembled argument string as sent."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ChatMessage:
    """A message in conversation order. Assistant tool requests may have null content.

    Use ``tool_calls`` on the assistant message and echo each call's ID as
    ``tool_call_id`` on its corresponding tool-result message.
    """

    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: Sequence[ToolCall] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    """A named function and the JSON Schema for its arguments."""

    name: str
    description: str = ""
    parameters: dict[str, object] = field(default_factory=lambda: {"type": "object", "properties": {}})


class TokenUsage(TypedDict):
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: NotRequired[int]
    cache_creation_tokens: NotRequired[int]
    cache_creation_1h_tokens: NotRequired[int]


@dataclass(frozen=True)
class TransportResult:
    """One model turn. ``None`` represents unreported usage or finish reason."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: TokenUsage | None = None
    finish_reason: str | None = None
    cancelled: bool = False
    thinking: str = ""
    billed_cost_usd: float | None = None


class CancelToken:
    """A one-way cancellation signal for the active connection or subprocess."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._close_hook: Callable[[], None] | None = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for cancellation and return whether it was signalled."""
        return self._event.wait(timeout)

    def set_close_hook(self, hook: Callable[[], None] | None) -> None:
        """Register the active resource's close operation, or clear it with ``None``.

        Registration after cancellation runs the hook immediately. Hooks run
        outside the token lock and must tolerate a resource closing concurrently.
        """
        with self._lock:
            if not self._event.is_set():
                self._close_hook = hook
                return
        if hook is not None:
            hook()

    def cancel(self) -> None:
        """Signal cancellation and invoke the registered hook once."""
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            hook, self._close_hook = self._close_hook, None
        if hook is not None:
            hook()


class TransportError(RuntimeError):
    """A model-turn failure whose message omits credentials and endpoint URLs.

    The message is the redacted, user-facing reason. Callers report it without
    inspecting provider bodies, which may echo the key or the full URL.
    """

    def __init__(self, reason: str, *, retry_after_sec: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after_sec = retry_after_sec


class ContextTooLongError(TransportError):
    """The conversation no longer fits the model's context window."""


_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_ERROR_BYTES = 1024 * 1024
_INVALID_BASE_URL = "The API base URL must be an HTTP(S) URL with a host"
_CONTEXT_MARKERS = (
    "context_length_exceeded",
    "context length exceeded",
    "exceeds the context length",
    "maximum context length",
    "context_window_exceeded",
    "context window exceeded",
    "exceeds the context window",
    "exceed context limit",
    "exceeds context limit",
    "exceeds the context limit",
    "prompt is too long",
    "input is too long",
)
_HTTP_ERROR_REASONS = {
    401: "Authentication failed (HTTP 401)",
    403: "Access forbidden (HTTP 403)",
    429: "Rate limited or quota exhausted (HTTP 429)",
}


def _shutdown_socket(sock: socket.socket) -> None:
    # Closing the buffered response here could wait for the reader's lock.
    # Shut down TCP so the reader can close the response and any TLS state.
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


def _endpoint_address(
    base_url: str, resource: str, *, anthropic: bool = False, responses: bool = False,
) -> tuple[str, str, int | None, str]:
    cleaned = base_url.strip()
    try:
        parts = urllib.parse.urlsplit(cleaned)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise TransportError(_INVALID_BASE_URL) from None
    if (
        parts.scheme not in ("http", "https")
        or not host
        or any(char.isspace() for char in cleaned)
    ):
        raise TransportError(_INVALID_BASE_URL)
    if anthropic:
        path = anthropic_messages.messages_resource_path(parts.path)
    elif responses:
        path = openai_responses.responses_resource_path(parts.path)
    else:
        path = f"{parts.path.rstrip('/')}/{resource}"
    if parts.query:
        path = f"{path}?{parts.query}"
    return parts.scheme, host, port, path


def _message_payload(message: ChatMessage) -> dict[str, object]:
    content = message.content if message.tool_calls else (message.content or "")
    payload: dict[str, object] = {"role": message.role, "content": content}
    if message.tool_calls:
        payload["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        payload["tool_call_id"] = message.tool_call_id
    return payload


def _request_payload(
    model: str,
    messages: Sequence[ChatMessage],
    tools: Sequence[ToolSpec] | None,
    effort: str | None,
    stream: bool,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": model,
        "messages": [_message_payload(message) for message in messages],
    }
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]
    if effort:
        payload["reasoning_effort"] = effort
    if stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
    return payload


def _parse_usage(value: object) -> TokenUsage | None:
    if not isinstance(value, dict):
        return None
    prompt_tokens = value.get("prompt_tokens")
    completion_tokens = value.get("completion_tokens")
    if type(prompt_tokens) is not int or type(completion_tokens) is not int:
        # Some compatible gateways forward native Messages usage as-is.
        return anthropic_messages._assistant_usage(value)
    if prompt_tokens < 0 or completion_tokens < 0:
        return None
    usage = TokenUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    details = value.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else None
    if cached is None:
        cached = value.get("prompt_cache_hit_tokens", value.get("cache_read_input_tokens"))
    if type(cached) is int and 0 <= cached <= prompt_tokens:
        usage["cached_tokens"] = cached
    creation = details.get("cache_creation_tokens") if isinstance(details, Mapping) else None
    if creation is None:
        creation = value.get("cache_creation_input_tokens")
    if type(creation) is int and 0 <= creation <= prompt_tokens - usage.get("cached_tokens", 0):
        usage["cache_creation_tokens"] = creation
    return usage


def _billed_cost(value: object) -> float | None:
    # Only consume a field explicitly identified as a USD charge.
    amount = value.get("billed_cost_usd") if isinstance(value, Mapping) else None
    if type(amount) not in (int, float) or not 0 <= amount < float("inf"):
        return None
    try:
        return float(amount)
    except OverflowError:
        return None


def _parse_tool_calls(value: object) -> list[ToolCall]:
    if not isinstance(value, list):
        return []
    calls: list[ToolCall] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(function := item.get("function"), dict):
            raise TransportError("Malformed Chat Completions tool call")
        call_id = item.get("id")
        name = function.get("name")
        arguments = function.get("arguments")
        if not (isinstance(call_id, str) and isinstance(name, str) and isinstance(arguments, str)):
            raise TransportError("Malformed Chat Completions tool call")
        calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
    return calls


@dataclass
class _ToolCallFragments:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)


def _merge_tool_deltas(assembled: dict[int, _ToolCallFragments], value: object) -> None:
    if not isinstance(value, list):
        return
    for item in value:
        if not isinstance(item, dict):
            raise TransportError("Malformed Chat Completions tool call")
        index = item.get("index")
        if type(index) is not int or index < 0:
            raise TransportError("Malformed Chat Completions tool call index")
        entry = assembled.setdefault(index, _ToolCallFragments())
        call_id = item.get("id")
        if isinstance(call_id, str) and call_id:
            entry.id = call_id
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if isinstance(name, str) and name:
            entry.name = name
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            entry.arguments.append(arguments)


def _raise_model_error(detail: str, reason: str) -> NoReturn:
    lowered = detail.lower()
    if any(marker in lowered for marker in _CONTEXT_MARKERS):
        raise ContextTooLongError("The conversation exceeded the model's context window")
    raise TransportError(reason)


def _http_error_detail(response: http.client.HTTPResponse) -> str:
    return response.read(_MAX_ERROR_BYTES).decode("utf-8", errors="replace")


def _rejects_stream_options(detail: str) -> bool:
    lowered = detail.casefold()
    return "stream_options" in lowered and any(marker in lowered for marker in (
        "unsupported", "not supported", "unknown", "unexpected", "unrecognized",
        "extra inputs are not permitted", "not allowed",
    ))


def _raise_http_error(response: http.client.HTTPResponse, detail: str | None = None) -> NoReturn:
    reason = _HTTP_ERROR_REASONS.get(response.status)
    if reason is not None:
        retry = response.getheader("Retry-After") if response.status == 429 else None
        seconds = None
        if retry:
            seconds = parse_quota_signal("", provider_type="http", headers={"Retry-After": retry}).retry_after_sec
        raise TransportError(reason, retry_after_sec=seconds)
    _raise_model_error(
        detail if detail is not None else _http_error_detail(response),
        f"Chat Completions request failed (HTTP {response.status})",
    )


def _network_error(exc: OSError | ValueError | http.client.HTTPException, timeout_sec: float) -> TransportError:
    if isinstance(exc, TimeoutError):
        return TransportError(f"Request timed out after {timeout_sec:g}s")
    if isinstance(exc, ConnectionRefusedError):
        return TransportError("Connection refused")
    if isinstance(exc, http.client.RemoteDisconnected):
        return TransportError("Connection closed without a response")
    return TransportError("Network request failed")


def _decode_response(raw: bytes) -> dict[str, object]:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise TransportError("Malformed Chat Completions response") from None
    if not isinstance(data, dict):
        raise TransportError("Malformed Chat Completions response")
    error = data.get("error")
    if isinstance(error, dict):
        error = " ".join(value for value in error.values() if isinstance(value, str))
    if isinstance(error, str):
        _raise_model_error(error, "The model returned an error")
    return data


def _read_completion(
    response: http.client.HTTPResponse, cancel_token: CancelToken | None,
) -> TransportResult:
    raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if cancel_token is not None and cancel_token.cancelled:
        return TransportResult(cancelled=True)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise TransportError("Chat Completions response exceeded the size limit")
    data = _decode_response(raw)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise TransportError("Malformed Chat Completions response: missing choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise TransportError("Malformed Chat Completions response: missing message")
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    if not isinstance(reasoning, str):
        reasoning = message.get("reasoning")
    finish_reason = choices[0].get("finish_reason")
    return TransportResult(
        text=content if isinstance(content, str) else "",
        tool_calls=_parse_tool_calls(message.get("tool_calls")),
        usage=_parse_usage(data.get("usage")),
        billed_cost_usd=_billed_cost(data.get("usage")),
        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        thinking=reasoning if isinstance(reasoning, str) else "",
    )


def _read_stream(
    response: http.client.HTTPResponse,
    cancel_token: CancelToken | None,
    on_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> TransportResult:
    parts: list[str] = []
    thinking_parts: list[str] = []
    assembled: dict[int, _ToolCallFragments] = {}
    usage: TokenUsage | None = None
    billed_cost: float | None = None
    finish_reason: str | None = None
    total_bytes = 0
    while cancel_token is None or not cancel_token.cancelled:
        remaining = _MAX_RESPONSE_BYTES - total_bytes
        try:
            raw = response.readline(remaining + 1)
        except (OSError, http.client.HTTPException):
            if cancel_token is not None and cancel_token.cancelled:
                break
            raise
        if not raw or (cancel_token is not None and cancel_token.cancelled):
            break
        total_bytes += len(raw)
        if total_bytes > _MAX_RESPONSE_BYTES:
            raise TransportError("Chat Completions response exceeded the size limit")
        if not raw.startswith(b"data:"):
            continue
        event = raw[len(b"data:"):].strip()
        if not event:
            continue
        if event == b"[DONE]":
            break
        chunk = _decode_response(event)
        reported_usage = _parse_usage(chunk.get("usage"))
        if reported_usage is not None:
            usage = reported_usage
        if (cost := _billed_cost(chunk.get("usage"))) is not None:
            billed_cost = cost
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        choice = choices[0]
        reason = choice.get("finish_reason")
        if isinstance(reason, str):
            finish_reason = reason
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        reasoning = delta.get("reasoning_content")
        if not isinstance(reasoning, str):
            reasoning = delta.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            thinking_parts.append(reasoning)
            if on_thinking_delta is not None:
                on_thinking_delta(reasoning)
        content = delta.get("content")
        if isinstance(content, str) and content:
            parts.append(content)
            if on_delta is not None:
                on_delta(content)
        _merge_tool_deltas(assembled, delta.get("tool_calls"))
    cancelled = cancel_token is not None and cancel_token.cancelled
    tool_calls = [] if cancelled else [
        ToolCall(id=entry.id, name=entry.name, arguments="".join(entry.arguments))
        for _, entry in sorted(assembled.items())
    ]
    return TransportResult(
        text="".join(parts),
        tool_calls=tool_calls,
        usage=usage,
        billed_cost_usd=billed_cost,
        finish_reason=finish_reason,
        cancelled=cancelled,
        thinking="".join(thinking_parts),
    )


_POOL_IDLE_TTL_SEC = 55.0
_POOL_MAX_PER_KEY = 4
_POOL_MAX_TOTAL = 16
_DRAIN_TAIL_BYTES = 4096
_STALE_REUSED_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
)
_PoolKey = tuple[type[http.client.HTTPConnection], str, str, int]


def _safe_close_connection(connection: http.client.HTTPConnection) -> None:
    try:
        connection.close()
    except OSError:
        pass


class _ConnectionPool:
    """Thread-safe LIFO pool of idle HTTP(S) Keep-Alive connections."""

    def __init__(
        self,
        *,
        idle_ttl_sec: float = _POOL_IDLE_TTL_SEC,
        max_per_key: int = _POOL_MAX_PER_KEY,
        max_total: int = _POOL_MAX_TOTAL,
    ) -> None:
        self._idle_ttl_sec = idle_ttl_sec
        self._max_per_key = max_per_key
        self._max_total = max_total
        self._lock = threading.Lock()
        self._buckets: dict[_PoolKey, deque[tuple[float, http.client.HTTPConnection]]] = {}

    def _total_count(self) -> int:
        return sum(len(bucket) for bucket in self._buckets.values())

    def acquire(
        self,
        key: _PoolKey,
        timeout_sec: float,
        *,
        force_fresh: bool = False,
    ) -> tuple[http.client.HTTPConnection, bool]:
        connection_class, _, host, port = key
        reused_candidates: list[http.client.HTTPConnection] = []
        discarded: list[http.client.HTTPConnection] = []
        if not force_fresh:
            now = time.monotonic()
            with self._lock:
                bucket = self._buckets.get(key)
                while bucket:
                    stored_at, conn = bucket.pop()
                    if (now - stored_at) > self._idle_ttl_sec or conn.sock is None:
                        discarded.append(conn)
                        continue
                    reused_candidates.append(conn)
                if bucket is not None and not bucket:
                    self._buckets.pop(key, None)

        for conn in discarded:
            _safe_close_connection(conn)

        for idx, conn in enumerate(reused_candidates):
            sock = conn.sock
            if sock is None:
                _safe_close_connection(conn)
                continue
            try:
                conn.timeout = timeout_sec
                sock.settimeout(timeout_sec)
            except OSError:
                _safe_close_connection(conn)
                continue
            # Put any remaining valid candidates back before returning the selected one.
            remaining = reused_candidates[idx + 1 :]
            if remaining:
                with self._lock:
                    bucket = self._buckets.setdefault(key, deque())
                    now = time.monotonic()
                    for extra in reversed(remaining):
                        if len(bucket) < self._max_per_key:
                            bucket.append((now, extra))
                        else:
                            _safe_close_connection(extra)
            return conn, True

        return connection_class(host, port, timeout=timeout_sec), False

    def release(self, key: _PoolKey, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            _safe_close_connection(conn)
            return
        evicted: list[http.client.HTTPConnection] = []
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            bucket.append((now, conn))
            while len(bucket) > self._max_per_key:
                _, old_conn = bucket.popleft()
                evicted.append(old_conn)
            while self._total_count() > self._max_total:
                oldest_key: _PoolKey | None = None
                oldest_ts = float("inf")
                for b_key, b_deque in self._buckets.items():
                    if b_deque and b_deque[0][0] < oldest_ts:
                        oldest_ts = b_deque[0][0]
                        oldest_key = b_key
                if oldest_key is None:
                    break
                target_bucket = self._buckets[oldest_key]
                _, old_conn = target_bucket.popleft()
                if not target_bucket:
                    self._buckets.pop(oldest_key, None)
                evicted.append(old_conn)
        for old_conn in evicted:
            _safe_close_connection(old_conn)

    def close_all(self) -> None:
        with self._lock:
            to_close = [
                conn
                for bucket in self._buckets.values()
                for _, conn in bucket
            ]
            self._buckets.clear()
        for conn in to_close:
            _safe_close_connection(conn)


_CONNECTION_POOL = _ConnectionPool()


def close_idle_connections() -> None:
    """Close all idle Keep-Alive connections held in the transport pool."""
    _CONNECTION_POOL.close_all()


atexit.register(close_idle_connections)


def chat_completions(
    *,
    base_url: str,
    model: str,
    messages: Sequence[ChatMessage],
    api_key: str | None = None,
    headers: Mapping[str, str] | None = None,
    effort: str | None = None,
    tools: Sequence[ToolSpec] | None = None,
    stream: bool = False,
    timeout_sec: float = 60.0,
    on_delta: Callable[[str], None] | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
    cancel_token: CancelToken | None = None,
    cancel: CancelToken | None = None,
    timeout: float | None = None,
    session_id: str | None = None,
) -> TransportResult:
    """Submit one model turn to ``base_url`` with ``/chat/completions`` appended.

    Pass the model ID, conversation in order, optional reasoning effort and
    function schemas. The already-resolved ``api_key`` supplies bearer
    authentication. ``headers`` supplies additional request headers.

    With ``stream=True``, deliver each text fragment to ``on_delta`` on the
    reading thread and assemble tool arguments by call index through ``[DONE]``.
    ``timeout_sec`` bounds blocking network operations. The cancellation token
    interrupts the active connection when signalled. The optional ``cancel``
    and ``timeout`` arguments override ``cancel_token`` and ``timeout_sec``.

    Return the assembled text, tool calls in provider order, reported usage
    and finish reason. The caller handles any requested tool execution and
    subsequent turns. Cancellation returns partial text and an empty tool-call
    list with ``cancelled=True``.
    """
    if cancel is not None:
        cancel_token = cancel
    if timeout is not None:
        timeout_sec = timeout
    if cancel_token is not None and cancel_token.cancelled:
        return TransportResult(cancelled=True)

    effective_base_url = base_url
    use_responses = False
    if opencode_api.is_opencode_url(base_url):
        protocol, effective_base_url = opencode_api.resolve_opencode_target(model, base_url=base_url)
        anthropic = protocol == "messages"
        use_responses = protocol == "responses"
    else:
        anthropic = anthropic_messages.is_anthropic_api(effective_base_url)
    scheme, host, port, path = _endpoint_address(
        effective_base_url,
        "messages" if anthropic else ("responses" if use_responses else "chat/completions"),
        anthropic=anthropic,
        responses=use_responses,
    )
    if anthropic:
        payload = anthropic_messages.build_messages_payload(model, messages, tools, effort, stream)
    elif use_responses:
        payload = openai_responses.build_responses_payload(model, messages, tools, effort, stream)
    else:
        payload = _request_payload(model, messages, tools, effort, stream)
    request_headers = {"content-type": "application/json"}
    if stream:
        request_headers["accept"] = "text/event-stream"
    if anthropic:
        if headers:
            request_headers.update((name.lower(), value) for name, value in headers.items())
        request_headers = anthropic_messages.apply_anthropic_headers(
            request_headers, api_key=api_key, url=base_url, credentials_path=None, lowercase=True,
        )
    else:
        if api_key:
            request_headers["authorization"] = f"Bearer {api_key}"
        if headers:
            request_headers.update((name.lower(), value) for name, value in headers.items())
        request_headers.update(anthropic_workspace_headers(base_url, None, request_headers))
    request_headers.update(
        opencode_api.opencode_go_session_headers(
            effective_base_url, request_headers, session_id=session_id,
        )
    )
    request_headers.setdefault("connection", "keep-alive")

    connection_class = (
        http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    )
    if port is None:
        port = connection_class.default_port
    pool_key: _PoolKey = (connection_class, scheme, host, port)
    body_bytes = json.dumps(payload).encode("utf-8")
    force_fresh = False
    while True:
        try:
            connection, reused = _CONNECTION_POOL.acquire(pool_key, timeout_sec, force_fresh=force_fresh)
        except http.client.InvalidURL:
            raise TransportError(_INVALID_BASE_URL) from None
        keep_alive = False
        try:
            if not reused:
                connection.connect()
            if cancel_token is not None:
                # getresponse may transfer the socket from the connection to the response.
                sock = connection.sock
                if sock is not None:
                    cancel_token.set_close_hook(lambda: _shutdown_socket(sock))
                if cancel_token.cancelled:
                    return TransportResult(cancelled=True)
            try:
                connection.request("POST", path, body=body_bytes, headers=request_headers)
                response = connection.getresponse()
            except _STALE_REUSED_ERRORS:
                if reused and not (cancel_token is not None and cancel_token.cancelled):
                    force_fresh = True
                    continue
                raise
            with response:
                if cancel_token is not None and cancel_token.cancelled:
                    return TransportResult(cancelled=True)
                if not 200 <= response.status < 300:
                    detail = None
                    if "stream_options" in payload and response.status in (400, 422):
                        detail = _http_error_detail(response)
                        if _rejects_stream_options(detail):
                            # Some Chat Completions-compatible services accept SSE without stream_options.
                            del payload["stream_options"]
                            body_bytes = json.dumps(payload).encode("utf-8")
                            continue
                    _raise_http_error(response, detail)
                if anthropic:
                    if stream:
                        result = anthropic_messages.read_messages_stream(response, cancel_token, on_delta, on_thinking_delta)
                    else:
                        result = anthropic_messages.read_messages_completion(response, cancel_token)
                elif use_responses:
                    if stream:
                        result = openai_responses.read_responses_stream(response, cancel_token, on_delta, on_thinking_delta)
                    else:
                        result = openai_responses.read_responses_completion(response, cancel_token)
                elif stream:
                    result = _read_stream(response, cancel_token, on_delta, on_thinking_delta)
                else:
                    result = _read_completion(response, cancel_token)
                if not result.cancelled and not getattr(response, "will_close", True) and connection.sock is not None:
                    if not response.isclosed():
                        sock = connection.sock
                        try:
                            if sock is not None:
                                sock.settimeout(0.5)
                            response.read(_DRAIN_TAIL_BYTES)
                        except (OSError, http.client.HTTPException):
                            pass
                        finally:
                            if sock is not None:
                                try:
                                    sock.settimeout(timeout_sec)
                                except OSError:
                                    pass
                    if response.isclosed() and connection.sock is not None:
                        keep_alive = True
                return result
        except (TransportError, OSError, ValueError, http.client.HTTPException) as exc:
            if cancel_token is not None and cancel_token.cancelled:
                return TransportResult(cancelled=True)
            if isinstance(exc, TransportError):
                raise
            raise _network_error(exc, timeout_sec) from None
        finally:
            if cancel_token is not None:
                cancel_token.set_close_hook(None)
            if keep_alive:
                _CONNECTION_POOL.release(pool_key, connection)
            else:
                _safe_close_connection(connection)
