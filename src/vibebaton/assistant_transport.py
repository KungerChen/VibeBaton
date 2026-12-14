"""Shared contracts for the Studio assistant's isolated model transports."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, NoReturn, TypedDict

from . import anthropic_messages, openai_responses, opencode_api
from .assistant_cli import run_read_only_cli as run_read_only_cli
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


@dataclass(frozen=True)
class TransportResult:
    """One model turn. ``None`` represents unreported usage or finish reason."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: TokenUsage | None = None
    finish_reason: str | None = None
    cancelled: bool = False
    thinking: str = ""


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

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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
    "context window exceeded",
    "exceeds the context window",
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
    return payload


def _parse_usage(value: object) -> TokenUsage | None:
    if not isinstance(value, dict):
        return None
    prompt_tokens = value.get("prompt_tokens")
    completion_tokens = value.get("completion_tokens")
    if type(prompt_tokens) is not int or type(completion_tokens) is not int:
        return None
    if prompt_tokens < 0 or completion_tokens < 0:
        return None
    return TokenUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)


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


def _raise_http_error(response: http.client.HTTPResponse) -> NoReturn:
    reason = _HTTP_ERROR_REASONS.get(response.status)
    if reason is not None:
        raise TransportError(reason)
    detail = response.read(_MAX_ERROR_BYTES).decode("utf-8", errors="replace")
    _raise_model_error(detail, f"Chat Completions request failed (HTTP {response.status})")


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
    finish_reason: str | None = None
    while cancel_token is None or not cancel_token.cancelled:
        try:
            raw = response.readline()
        except (OSError, http.client.HTTPException):
            if cancel_token is not None and cancel_token.cancelled:
                break
            raise
        if not raw or (cancel_token is not None and cancel_token.cancelled):
            break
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
        finish_reason=finish_reason,
        cancelled=cancelled,
        thinking="".join(thinking_parts),
    )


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
    encoded = json.dumps(payload).encode("utf-8")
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

    connection_class = (
        http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    )
    if port is None:
        port = connection_class.default_port
    try:
        connection = connection_class(host, port, timeout=timeout_sec)
    except http.client.InvalidURL:
        raise TransportError(_INVALID_BASE_URL) from None
    try:
        connection.connect()
        if cancel_token is not None:
            # getresponse may transfer the socket from the connection to the response.
            sock = connection.sock
            if sock is not None:
                cancel_token.set_close_hook(lambda: _shutdown_socket(sock))
            if cancel_token.cancelled:
                return TransportResult(cancelled=True)
        connection.request("POST", path, body=encoded, headers=request_headers)
        with connection.getresponse() as response:
            if cancel_token is not None and cancel_token.cancelled:
                return TransportResult(cancelled=True)
            if not 200 <= response.status < 300:
                _raise_http_error(response)
            if anthropic:
                if stream:
                    return anthropic_messages.read_messages_stream(response, cancel_token, on_delta, on_thinking_delta)
                return anthropic_messages.read_messages_completion(response, cancel_token)
            if use_responses:
                if stream:
                    return openai_responses.read_responses_stream(response, cancel_token, on_delta, on_thinking_delta)
                return openai_responses.read_responses_completion(response, cancel_token)
            if stream:
                return _read_stream(response, cancel_token, on_delta, on_thinking_delta)
            return _read_completion(response, cancel_token)
    except (TransportError, OSError, ValueError, http.client.HTTPException) as exc:
        if cancel_token is not None and cancel_token.cancelled:
            return TransportResult(cancelled=True)
        if isinstance(exc, TransportError):
            raise
        raise _network_error(exc, timeout_sec) from None
    finally:
        if cancel_token is not None:
            cancel_token.set_close_hook(None)
        connection.close()
