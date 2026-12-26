"""OpenAI Responses API request/response translation for OpenCode and compatible endpoints."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .assistant_transport import CancelToken, ChatMessage, TokenUsage, ToolCall, ToolSpec, TransportResult


def responses_resource_path(base_path: str) -> str:
    """Return the Responses endpoint path relative to ``base_path``."""
    prefix = base_path.rstrip("/")
    if not prefix:
        return "/v1/responses"
    if prefix.endswith("/responses"):
        return prefix
    return f"{prefix}/responses"


def build_responses_payload(
    model: str,
    messages: Sequence[ChatMessage],
    tools: Sequence[ToolSpec] | None = None,
    effort: str | None = None,
    stream: bool = False,
) -> dict[str, object]:
    """Build an OpenAI ``/v1/responses`` payload from neutral chat structures."""
    instructions: list[str] = []
    items: list[dict[str, object]] = []

    for message in messages:
        if message.role == "system":
            if isinstance(message.content, str) and message.content:
                instructions.append(message.content)
            continue
        if message.role == "user":
            items.append({"type": "message", "role": "user", "content": message.content or ""})
            continue
        if message.role == "assistant":
            if message.content:
                items.append({"type": "message", "role": "assistant", "content": message.content})
            for call in message.tool_calls:
                items.append({
                    "type": "function_call",
                    "call_id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                })
            continue
        if message.role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": message.tool_call_id or "",
                "output": message.content or "",
            })

    payload: dict[str, object] = {"model": model, "input": items}
    if instructions:
        payload["instructions"] = "\n\n".join(instructions)
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in tools
        ]
    if effort:
        payload["reasoning"] = {"effort": effort}
    if stream:
        payload["stream"] = True
    return payload


def _parse_usage(raw_usage: object) -> tuple[int, int, int, bool]:
    if not isinstance(raw_usage, Mapping):
        return 0, 0, 0, False
    input_tokens = raw_usage.get("input_tokens", 0)
    output_tokens = raw_usage.get("output_tokens", 0)
    details = raw_usage.get("input_tokens_details")
    cached_tokens = details.get("cached_tokens", 0) if isinstance(details, Mapping) else 0
    if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens, cached_tokens)):
        return 0, 0, 0, False
    reported = "input_tokens" in raw_usage or "output_tokens" in raw_usage
    return input_tokens, output_tokens, cached_tokens, reported


def _assistant_usage(raw_usage: object) -> TokenUsage | None:
    from .assistant_transport import TokenUsage

    if not isinstance(raw_usage, Mapping):
        return None
    prompt, completion = raw_usage.get("input_tokens"), raw_usage.get("output_tokens")
    if type(prompt) is not int or type(completion) is not int or min(prompt, completion) < 0:
        return None
    usage = TokenUsage(prompt_tokens=prompt, completion_tokens=completion)
    details = raw_usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else None
    if type(cached) is int and 0 <= cached <= prompt:
        usage["cached_tokens"] = cached
    creation = details.get("cache_creation_tokens") if isinstance(details, Mapping) else None
    if type(creation) is int and 0 <= creation <= prompt - usage.get("cached_tokens", 0):
        usage["cache_creation_tokens"] = creation
    return usage


def _extract_output(data: Mapping[str, object]) -> tuple[str, str, list[dict[str, str]]]:
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    calls: list[dict[str, str]] = []

    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, Mapping):
                continue
            item_type = item.get("type")
            if item_type == "message":
                content = item.get("content")
                if isinstance(content, str):
                    text_parts.append(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, Mapping) and part.get("type") in ("output_text", "text"):
                            val = part.get("text")
                            if isinstance(val, str):
                                text_parts.append(val)
            elif item_type == "reasoning":
                summary = item.get("summary")
                if isinstance(summary, list):
                    for part in summary:
                        if isinstance(part, Mapping) and isinstance(val := part.get("text"), str) and val:
                            thinking_parts.append(val)
                content = item.get("content")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, Mapping) and isinstance(val := part.get("text"), str) and val:
                            thinking_parts.append(val)
            elif item_type == "function_call":
                call_id = item.get("call_id") or item.get("id")
                name = item.get("name")
                arguments = item.get("arguments")
                if isinstance(call_id, str) and isinstance(name, str):
                    calls.append({
                        "id": call_id,
                        "name": name,
                        "arguments": arguments if isinstance(arguments, str) else "{}",
                    })

    if not text_parts and isinstance(output_text := data.get("output_text"), str):
        text_parts.append(output_text)

    return "".join(text_parts), "\n\n".join(thinking_parts), calls


def _error_detail(error: object) -> str:
    if isinstance(error, Mapping):
        return " ".join(value for value in error.values() if isinstance(value, str))
    if isinstance(error, str):
        return error
    return ""


def _raise_if_response_failed(data: Mapping[str, object], *, force: bool = False) -> None:
    from .assistant_transport import _raise_model_error

    error = data.get("error")
    status = data.get("status")
    if not force and not error and status != "failed":
        return
    _raise_model_error(_error_detail(error), "The model returned an error")


def _responses_finish_reason(
    data: Mapping[str, object] | None,
    *,
    has_tool_calls: bool,
    incomplete: bool = False,
) -> str | None:
    if has_tool_calls:
        return "tool_calls"
    status = data.get("status") if isinstance(data, Mapping) else None
    if incomplete or status == "incomplete":
        details = data.get("incomplete_details") if isinstance(data, Mapping) else None
        reason = details.get("reason") if isinstance(details, Mapping) else None
        if reason == "max_output_tokens":
            return "length"
        if isinstance(reason, str) and reason:
            return reason
        return "incomplete"
    if status == "completed":
        return "stop"
    return None


def parse_responses_completion_for_http(body: bytes, *, review: bool = False) -> tuple[str, int, int, int, bool]:
    """Decode a Responses API JSON body for ``http_provider``."""
    data = json.loads(body)
    if not isinstance(data, Mapping):
        raise ValueError("Responses API response must be a JSON object.")
    if data.get("error") or data.get("status") == "failed":
        raise ValueError("Responses API did not complete successfully.")
    if review:
        if data.get("status") not in (None, "completed"):
            raise ValueError("Responses API did not complete successfully.")
        items = data.get("output", [])
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or item.get("error") or item.get("status", "completed") != "completed"
            or item.get("role", "assistant") != "assistant"
            for item in items
        ):
            raise ValueError("Incomplete Responses API output item.")
        if items:
            messages = [item for item in items if item.get("type") == "message"]
            if not messages:
                raise ValueError("Responses API returned no final review message.")
            final = messages[-1]
            content = final.get("content")
            if final.get("refusal") or (isinstance(content, list) and any(
                not isinstance(part, dict) or part.get("type") not in ("text", "output_text")
                or part.get("refusal") or part.get("status", "completed") != "completed" for part in content
            )):
                raise ValueError("Responses API refused or did not finish the review.")
            data = dict(data, output=[final], output_text=None)
    text, _, _ = _extract_output(data)
    if not text and data.get("status") not in ("completed", "incomplete"):
        raise ValueError("Responses API response is missing output text.")
    prompt_tokens, completion_tokens, cached_tokens, reported = _parse_usage(data.get("usage"))
    if review and cached_tokens > prompt_tokens:
        raise ValueError("Responses cached tokens exceed prompt tokens.")
    return text, prompt_tokens, completion_tokens, cached_tokens, reported


def read_responses_completion(response: object, cancel_token: CancelToken | None) -> TransportResult:
    """Decode one non-streaming OpenAI ``/v1/responses`` HTTP response."""
    from .assistant_transport import (
        _MAX_RESPONSE_BYTES,
        _billed_cost,
        ToolCall,
        TransportError,
        TransportResult,
        _decode_response,
    )

    raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if cancel_token is not None and cancel_token.cancelled:
        return TransportResult(cancelled=True)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise TransportError("Responses API response exceeded the size limit")
    data = _decode_response(raw)
    _raise_if_response_failed(data)
    text, thinking, raw_calls = _extract_output(data)
    tool_calls = [ToolCall(id=c["id"], name=c["name"], arguments=c["arguments"]) for c in raw_calls]
    usage = _assistant_usage(data.get("usage"))
    finish_reason = _responses_finish_reason(data, has_tool_calls=bool(tool_calls))
    return TransportResult(
        text=text,
        thinking=thinking,
        tool_calls=tool_calls,
        usage=usage,
        billed_cost_usd=_billed_cost(data.get("usage")),
        finish_reason=finish_reason,
    )


@dataclass
class _ResponsesCallFragments:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)


def read_responses_stream(
    response: object,
    cancel_token: CancelToken | None,
    on_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> TransportResult:
    """Read an OpenAI ``/v1/responses`` SSE response stream."""
    import http.client

    from .assistant_transport import (
        _billed_cost,
        ToolCall,
        TransportResult,
        _decode_response,
        _raise_model_error,
    )

    parts: list[str] = []
    thinking_parts: list[str] = []
    calls_by_id: dict[str, _ResponsesCallFragments] = {}
    usage: TokenUsage | None = None
    billed_cost: float | None = None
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
        event_bytes = raw[len(b"data:"):].strip()
        if not event_bytes:
            continue
        if event_bytes == b"[DONE]":
            break

        chunk = _decode_response(event_bytes)
        event_type = chunk.get("type")

        if event_type == "response.output_text.delta":
            delta = chunk.get("delta")
            if isinstance(delta, str) and delta:
                parts.append(delta)
                if on_delta is not None:
                    on_delta(delta)
        elif event_type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            delta = chunk.get("delta")
            if isinstance(delta, str) and delta:
                thinking_parts.append(delta)
                if on_thinking_delta is not None:
                    on_thinking_delta(delta)
        elif event_type == "response.output_item.added":
            item = chunk.get("item")
            if isinstance(item, Mapping) and item.get("type") == "function_call":
                item_id = str(item.get("id") or item.get("call_id") or "")
                call_id = str(item.get("call_id") or item.get("id") or "")
                name = str(item.get("name") or "")
                args = item.get("arguments")
                if item_id and name:
                    entry = calls_by_id.setdefault(item_id, _ResponsesCallFragments(id=call_id, name=name))
                    if isinstance(args, str) and args:
                        entry.arguments.append(args)
        elif event_type == "response.function_call_arguments.delta":
            item_id = str(chunk.get("item_id") or "")
            delta = chunk.get("delta")
            if item_id and isinstance(delta, str):
                entry = calls_by_id.setdefault(item_id, _ResponsesCallFragments(id=item_id))
                entry.arguments.append(delta)
        elif event_type == "response.function_call_arguments.done":
            item_id = str(chunk.get("item_id") or "")
            args = chunk.get("arguments")
            if item_id and isinstance(args, str) and item_id in calls_by_id and not calls_by_id[item_id].arguments:
                calls_by_id[item_id].arguments.append(args)
        elif event_type == "error":
            _raise_model_error(_error_detail(chunk), "The model returned an error")
        elif event_type == "response.failed":
            resp_obj = chunk.get("response")
            if isinstance(resp_obj, Mapping):
                _raise_if_response_failed(resp_obj, force=True)
            else:
                _raise_model_error(_error_detail(chunk), "The model returned an error")
        elif event_type in ("response.completed", "response.incomplete"):
            resp_obj = chunk.get("response")
            if isinstance(resp_obj, Mapping):
                _raise_if_response_failed(resp_obj)
                usage = _assistant_usage(resp_obj.get("usage"))
                billed_cost = _billed_cost(resp_obj.get("usage"))
                if not parts or not calls_by_id:
                    full_text, full_thinking, raw_calls = _extract_output(resp_obj)
                    if not parts and full_text:
                        parts.append(full_text)
                        if on_delta is not None:
                            on_delta(full_text)
                    if not thinking_parts and full_thinking:
                        thinking_parts.append(full_thinking)
                        if on_thinking_delta is not None:
                            on_thinking_delta(full_thinking)
                    if not calls_by_id and raw_calls:
                        for rc in raw_calls:
                            calls_by_id[rc["id"]] = _ResponsesCallFragments(
                                id=rc["id"], name=rc["name"], arguments=[rc["arguments"]],
                            )
                finish_reason = _responses_finish_reason(
                    resp_obj, has_tool_calls=bool(calls_by_id), incomplete=(event_type == "response.incomplete"),
                )
            elif event_type == "response.incomplete":
                finish_reason = "tool_calls" if calls_by_id else "incomplete"
            break

    cancelled = cancel_token is not None and cancel_token.cancelled
    tool_calls = [] if cancelled else [
        ToolCall(id=entry.id, name=entry.name, arguments="".join(entry.arguments) or "{}")
        for entry in calls_by_id.values()
        if entry.id and entry.name
    ]
    if finish_reason is None and not cancelled:
        finish_reason = "tool_calls" if tool_calls else "stop"
    return TransportResult(
        text="".join(parts),
        thinking="".join(thinking_parts),
        tool_calls=tool_calls,
        usage=usage,
        billed_cost_usd=billed_cost,
        finish_reason=finish_reason,
        cancelled=cancelled,
    )
