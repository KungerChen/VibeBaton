"""Anthropic native Messages API request/response translation for api.anthropic.com."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import pricing, studio_settings

if TYPE_CHECKING:
    from .assistant_transport import CancelToken, ChatMessage, TokenUsage, ToolSpec, TransportResult


ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_OAUTH_BETA = "oauth-2025-04-20"
_ANTHROPIC_VERSION_HEADER = "anthropic-version"
_ANTHROPIC_BETA_HEADER = "anthropic-beta"
_MAX_OUTPUT_LEGACY = 4096
_MAX_OUTPUT_CLAUDE_35_37 = 8192
_MAX_OUTPUT_MODERN = 32000


def is_anthropic_api(base_url: str) -> bool:
    """Return True when ``base_url`` targets Anthropic's official API or OpenCode's Anthropic route."""
    try:
        parts = urllib.parse.urlsplit(base_url.strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host == studio_settings.ANTHROPIC_API_HOST:
        return True
    return (host == "opencode.ai" or host.endswith(".opencode.ai")) and "/anthropic" in parts.path.lower()


def messages_resource_path(base_path: str) -> str:
    """Return the Messages endpoint path relative to ``base_path``."""
    prefix = base_path.rstrip("/")
    if not prefix:
        return "/v1/messages"
    if prefix.endswith("/messages"):
        return prefix
    return f"{prefix}/messages"


def _merge_beta_header(existing: str | None, beta: str) -> str:
    if not existing or not existing.strip():
        return beta
    parts = [part.strip() for part in existing.split(",") if part.strip()]
    if any(part.lower() == beta.lower() for part in parts):
        return existing
    return ",".join([*parts, beta])


def _is_oauth_token(api_key: str | None, headers: Mapping[str, str]) -> bool:
    if api_key and api_key.startswith("sk-ant-oat"):
        return True
    for name, value in headers.items():
        if name.lower() == "authorization" and "sk-ant-oat" in value:
            return True
    return False


def apply_anthropic_headers(
    headers: Mapping[str, str],
    *,
    api_key: str | None,
    url: str,
    credentials_path: Path | None = None,
    lowercase: bool = False,
) -> dict[str, str]:
    """Attach Anthropic auth, version, beta, and optional workspace headers without overriding caller headers."""
    result: dict[str, str] = (
        {name.lower(): value for name, value in headers.items()}
        if lowercase
        else dict(headers)
    )
    existing_lower = {name.lower(): name for name in result}

    if _ANTHROPIC_VERSION_HEADER not in existing_lower:
        result[_ANTHROPIC_VERSION_HEADER] = ANTHROPIC_VERSION

    oauth = _is_oauth_token(api_key, result)
    try:
        host = (urllib.parse.urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        host = ""
    bearer_auth = oauth or host == "opencode.ai" or host.endswith(".opencode.ai")
    if api_key and "x-api-key" not in existing_lower and "authorization" not in existing_lower:
        if bearer_auth:
            result["authorization" if lowercase else "Authorization"] = f"Bearer {api_key}"
        else:
            result["x-api-key"] = api_key
            existing_lower["x-api-key"] = "x-api-key"

    if oauth:
        beta_key = existing_lower.get(_ANTHROPIC_BETA_HEADER, _ANTHROPIC_BETA_HEADER)
        result[beta_key] = _merge_beta_header(result.get(beta_key), ANTHROPIC_OAUTH_BETA)
        return result

    workspace_headers = studio_settings.anthropic_workspace_headers(url, credentials_path, result)
    if lowercase:
        result.update({name.lower(): value for name, value in workspace_headers.items()})
    else:
        result.update(workspace_headers)
    return result


def default_max_tokens(model: str) -> int:
    """Return a safe mandatory ``max_tokens`` ceiling for the target Anthropic model."""
    normalized = pricing.normalize_model_name(model).lower()
    if normalized.startswith(("claude-3-opus", "claude-3-sonnet", "claude-3-haiku")):
        return _MAX_OUTPUT_LEGACY
    if normalized.startswith(("claude-3-5-", "claude-3-7-")):
        return _MAX_OUTPUT_CLAUDE_35_37
    return _MAX_OUTPUT_MODERN


def _tool_input_object(arguments: object) -> dict[str, object]:
    if not isinstance(arguments, str) or not arguments.strip():
        return {}
    try:
        decoded = json.loads(arguments)
    except (ValueError, RecursionError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def build_messages_payload(
    model: str,
    messages: Sequence[ChatMessage],
    tools: Sequence[ToolSpec] | None = None,
    effort: str | None = None,
    stream: bool = False,
) -> dict[str, object]:
    """Build an Anthropic ``/v1/messages`` JSON payload from neutral chat structures."""
    system_parts: list[str] = []
    grouped: list[tuple[str, list[dict[str, object]]]] = []

    def append_turn(role: str, blocks: list[dict[str, object]]) -> None:
        if grouped and grouped[-1][0] == role:
            grouped[-1][1].extend(blocks)
        else:
            grouped.append((role, list(blocks)))

    for message in messages:
        if message.role == "system":
            if isinstance(message.content, str) and message.content:
                system_parts.append(message.content)
            continue
        if message.role == "user":
            append_turn("user", [{"type": "text", "text": message.content or ""}])
            continue
        if message.role == "assistant":
            blocks: list[dict[str, object]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            for call in message.tool_calls:
                blocks.append({
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": _tool_input_object(call.arguments),
                })
            if not blocks:
                blocks.append({"type": "text", "text": ""})
            append_turn("assistant", blocks)
            continue
        if message.role == "tool":
            append_turn("user", [{
                "type": "tool_result",
                "tool_use_id": message.tool_call_id or "",
                "content": message.content or "",
            }])

    out_messages: list[dict[str, object]] = []
    for role, blocks in grouped:
        if len(blocks) == 1 and blocks[0].get("type") == "text":
            out_messages.append({"role": role, "content": blocks[0]["text"]})
        else:
            out_messages.append({"role": role, "content": blocks})

    payload: dict[str, object] = {
        "model": model,
        "max_tokens": default_max_tokens(model),
        "messages": out_messages,
    }
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    if tools:
        payload["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": dict(tool.parameters),
            }
            for tool in tools
        ]
    if effort:
        payload["output_config"] = {"effort": effort}
    if stream:
        payload["stream"] = True
    return payload


def map_stop_reason(stop_reason: object) -> str | None:
    """Normalize Anthropic ``stop_reason`` values to neutral finish reasons."""
    if not isinstance(stop_reason, str):
        return None
    mapping = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "tool_use": "tool_calls",
        "max_tokens": "length",
    }
    return mapping.get(stop_reason, stop_reason)


def _int_count(usage: Mapping[str, object], key: str) -> int:
    value = usage.get(key)
    if value is None:
        return 0
    if type(value) is not int or value < 0:
        raise ValueError("Messages usage counts must be non-negative integers.")
    return value


def _parse_messages_usage(usage: object) -> tuple[int, int, int, bool]:
    if usage is None:
        return 0, 0, 0, False
    if not isinstance(usage, dict):
        raise ValueError("Messages usage must be an object.")
    uncached = _int_count(usage, "input_tokens")
    cache_creation = _int_count(usage, "cache_creation_input_tokens")
    cached = _int_count(usage, "cache_read_input_tokens")
    completion = _int_count(usage, "output_tokens")
    prompt = uncached + cache_creation + cached
    reported = "input_tokens" in usage or "output_tokens" in usage
    return prompt, completion, cached, reported


def parse_messages_completion_for_provider(body: bytes) -> tuple[str, int, int, int, bool]:
    """Parse an Anthropic ``/v1/messages`` JSON body for ``run_http_provider``."""
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Messages response must be a JSON object.")
    if data.get("type") == "error" or "error" in data:
        raise ValueError("Messages response reported an error.")
    content = data.get("content")
    if not isinstance(content, list):
        raise ValueError("Messages response is missing content blocks.")
    parts: list[str] = []
    saw_text = False
    for block in content:
        if not isinstance(block, dict):
            raise ValueError("Messages content block must be an object.")
        if block.get("type") == "text":
            text = block.get("text")
            if not isinstance(text, str):
                raise ValueError("Messages text block must contain text.")
            parts.append(text)
            saw_text = True
    if not saw_text:
        raise ValueError("Messages response is missing text content.")
    prompt, completion, cached, reported = _parse_messages_usage(data.get("usage"))
    return "".join(parts), prompt, completion, cached, reported


@dataclass
class _MessagesToolFragments:
    id: str = ""
    name: str = ""
    initial_input: dict[str, object] | None = None
    arguments: list[str] = field(default_factory=list)


def _usage_dict(input_tokens: int, cache_creation: int, cache_read: int, output_tokens: int) -> TokenUsage:
    from .assistant_transport import TokenUsage

    return TokenUsage(
        prompt_tokens=input_tokens + cache_creation + cache_read,
        completion_tokens=output_tokens,
    )


def read_messages_completion(response: object, cancel_token: CancelToken | None) -> TransportResult:
    """Decode one non-streaming Anthropic ``/v1/messages`` HTTP response."""
    from .assistant_transport import (
        _MAX_RESPONSE_BYTES,
        ToolCall,
        TransportError,
        TransportResult,
        _decode_response,
    )

    raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if cancel_token is not None and cancel_token.cancelled:
        return TransportResult(cancelled=True)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise TransportError("Messages response exceeded the size limit")
    data = _decode_response(raw)
    content = data.get("content")
    if not isinstance(content, list):
        raise TransportError("Malformed Messages response: missing content")

    parts: list[str] = []
    thinking_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    for block in content:
        if not isinstance(block, dict):
            raise TransportError("Malformed Messages response: invalid content block")
        kind = block.get("type")
        if kind == "thinking":
            thinking_val = block.get("thinking")
            if isinstance(thinking_val, str) and thinking_val:
                thinking_parts.append(thinking_val)
        elif kind == "text":
            text = block.get("text")
            if not isinstance(text, str):
                raise TransportError("Malformed Messages response: invalid text block")
            parts.append(text)
        elif kind == "tool_use":
            call_id = block.get("id")
            name = block.get("name")
            tool_input = block.get("input", {})
            if not isinstance(call_id, str) or not isinstance(name, str) or not isinstance(tool_input, dict):
                raise TransportError("Malformed Messages response: invalid tool_use block")
            encoded = json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))
            tool_calls.append(ToolCall(id=call_id, name=name, arguments=encoded))

    usage: TokenUsage | None = None
    try:
        prompt, completion, _, reported = _parse_messages_usage(data.get("usage"))
    except ValueError:
        reported = False
        prompt = completion = 0
    if reported:
        from .assistant_transport import TokenUsage

        usage = TokenUsage(prompt_tokens=prompt, completion_tokens=completion)

    return TransportResult(
        text="".join(parts),
        thinking="\n\n".join(thinking_parts),
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=map_stop_reason(data.get("stop_reason")),
    )


def read_messages_stream(
    response: object,
    cancel_token: CancelToken | None,
    on_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> TransportResult:
    """Read an Anthropic ``/v1/messages`` SSE response stream."""
    import http.client

    from .assistant_transport import (
        ToolCall,
        TransportError,
        TransportResult,
        _decode_response,
    )

    parts: list[str] = []
    thinking_parts: list[str] = []
    assembled: dict[int, _MessagesToolFragments] = {}
    finish_reason: str | None = None
    input_tokens = cache_creation = cache_read = output_tokens = 0
    usage_seen = False

    def update_usage(raw_usage: object) -> None:
        nonlocal input_tokens, cache_creation, cache_read, output_tokens, usage_seen
        if not isinstance(raw_usage, dict):
            return
        for key, setter in (
            ("input_tokens", "input"),
            ("cache_creation_input_tokens", "creation"),
            ("cache_read_input_tokens", "read"),
            ("output_tokens", "output"),
        ):
            val = raw_usage.get(key)
            if type(val) is int and val >= 0:
                usage_seen = True
                if setter == "input":
                    input_tokens = val
                elif setter == "creation":
                    cache_creation = val
                elif setter == "read":
                    cache_read = val
                else:
                    output_tokens = val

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
        event_bytes = raw[len(b"data:"):].strip()
        if not event_bytes:
            continue
        if event_bytes == b"[DONE]":
            break

        chunk = _decode_response(event_bytes)
        event_type = chunk.get("type")
        if event_type == "message_stop":
            break
        if event_type == "message_start":
            message = chunk.get("message")
            if isinstance(message, dict):
                update_usage(message.get("usage"))
                reason = map_stop_reason(message.get("stop_reason"))
                if reason is not None:
                    finish_reason = reason
            continue
        if event_type == "content_block_start":
            index = chunk.get("index")
            block = chunk.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use":
                if type(index) is not int or index < 0:
                    raise TransportError("Malformed Messages tool_use block index")
                call_id = block.get("id")
                name = block.get("name")
                if not isinstance(call_id, str) or not isinstance(name, str):
                    raise TransportError("Malformed Messages tool_use block")
                raw_input = block.get("input")
                assembled[index] = _MessagesToolFragments(
                    id=call_id,
                    name=name,
                    initial_input=raw_input if isinstance(raw_input, dict) else None,
                )
            continue
        if event_type == "content_block_delta":
            delta = chunk.get("delta")
            if not isinstance(delta, dict):
                continue
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
                    if on_delta is not None:
                        on_delta(text)
            elif delta_type == "thinking_delta":
                thinking_val = delta.get("thinking")
                if isinstance(thinking_val, str) and thinking_val:
                    thinking_parts.append(thinking_val)
                    if on_thinking_delta is not None:
                        on_thinking_delta(thinking_val)
            elif delta_type == "input_json_delta":
                index = chunk.get("index")
                partial = delta.get("partial_json")
                if type(index) is int and index in assembled and isinstance(partial, str):
                    assembled[index].arguments.append(partial)
            continue
        if event_type == "message_delta":
            delta = chunk.get("delta")
            if isinstance(delta, dict):
                reason = map_stop_reason(delta.get("stop_reason"))
                if reason is not None:
                    finish_reason = reason
            update_usage(chunk.get("usage"))

    cancelled = cancel_token is not None and cancel_token.cancelled
    tool_calls: list[ToolCall] = []
    if not cancelled:
        for _, entry in sorted(assembled.items()):
            if entry.arguments:
                arguments = "".join(entry.arguments)
            elif entry.initial_input is not None:
                arguments = json.dumps(entry.initial_input, ensure_ascii=False, separators=(",", ":"))
            else:
                arguments = "{}"
            tool_calls.append(ToolCall(id=entry.id, name=entry.name, arguments=arguments))

    usage = _usage_dict(input_tokens, cache_creation, cache_read, output_tokens) if usage_seen else None
    return TransportResult(
        text="".join(parts),
        thinking="".join(thinking_parts),
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=finish_reason,
        cancelled=cancelled,
    )
