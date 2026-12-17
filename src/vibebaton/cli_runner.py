"""Windows-hardened async CLI subprocess runner with stall guard & quota 429 detection."""

from __future__ import annotations

import asyncio
import errno
import inspect
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Literal, cast

from vibebaton import RESOURCE_ROOT
from . import live_output, pricing, quota_parser
from ._windows_job import _CREATE_SUSPENDED, _WindowsJob, _resume_job_child
from .config import PricingSettings, ProviderConfig
from .gate_log_io import open_gate_log
from .live_output import MAX_LIVE_OUTPUT_BYTES
from .model_speed import split_speed


CLIStatus = Literal["ok", "timeout", "stalled", "rate_limited", "auth_failed", "error"]


@dataclass
class CLIResult:
    status: CLIStatus
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    command: list[str]
    retry_after_sec: float | None = None
    output_file_text: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None
    parsed_text: str | None = None
    quota_kind: str = ""
    reset_at: float | None = None
    quota_summary: str = ""
    reliable_reset: bool = False
    failure_kind: str = ""
    call_id: str = ""
    artifact_key: str = ""
    invalid_utf8: bool = False
    output_truncated: bool = False

    @property
    def text(self) -> str:
        """Return the response text selected by the provider's output rules."""
        if self.parsed_text is not None:
            return self.parsed_text
        return self.output_file_text or self.stdout

    def failure_excerpt(self, limit: int | None = 500) -> str:
        """Return a readable diagnostic excerpt from stderr or structured stdout."""
        def clip(value: str) -> str:
            excerpt = value if limit is None else value[:limit]
            return excerpt.encode("utf-8", "backslashreplace").decode("utf-8")

        if self.stderr and self.stderr.strip():
            return clip(self.stderr.strip())
        if not self.stdout or not self.stdout.strip():
            return ""
        raw = self.stdout.strip()
        tail = raw[-262_144:]
        if len(raw) > 262_144 and "\n" in tail:
            # Drop the likely chopped first JSON line when inspecting only the stream tail.
            tail = tail.split("\n", 1)[1]

        doc = _json_object(tail)
        events = [doc] if doc is not None else [
            event for line in tail.splitlines() if (event := _json_object(line)) is not None
        ]
        if not events:
            return clip(raw)

        for event in reversed(events):
            err = _event_error_excerpt(event)
            if err:
                return clip(err)

        if self.parsed_text and self.parsed_text != self.stdout and self.parsed_text.strip():
            return clip(self.parsed_text.strip())

        rendered: list[str] = []
        for event in events:
            piece = live_output.render_line(json.dumps(event, ensure_ascii=False))
            if piece and piece.strip() and piece.strip() != "[done]":
                rendered.append(piece.strip())
        if rendered:
            joined = "\n".join(rendered)
            return joined if limit is None or len(joined) <= limit else joined[-limit:]

        return clip(f"CLI exited with status {self.status} (code {self.exit_code}) before producing a result")


@dataclass(frozen=True)
class ParsedCLIOutput:
    """A CLI response with usage normalized to cached tokens within the prompt."""

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    structured: bool = False
    error: str | None = None


_CLIFormat = Literal["claude", "codex", "dsh", "gemini", "agy"]
_JSONEvent = dict[str, object]
_DSH_USAGE_KEYS = ("usage", "token_usage", "metrics")
_DSH_CONTENT_FIELDS = ("result", "message", "text", "content")
_AGY_RESULT_TYPES = (None, "result", "response", "message", "assistant")
_DSH_RESPONSE_TYPES = ("assistant", "assistant_message", "message", "result", "text", "final", "done")


def unique_transport_object(pairs: list[tuple[str, object]]) -> _JSONEvent:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate transport field")
    return data


def _json_object(text: str) -> _JSONEvent | None:
    if not text.lstrip().startswith("{"):
        return None
    try:
        event = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return event if isinstance(event, dict) else None


def _usage_blocks(events: list[_JSONEvent], *keys: str) -> Iterator[_JSONEvent]:
    for event in events:
        for key in keys:
            usage = event.get(key)
            if isinstance(usage, dict):
                yield usage


def _token_count(usage: _JSONEvent, *keys: str) -> int:
    for key in keys:
        value = usage.get(key)
        if type(value) is int and value >= 0:
            return value
    return 0


def _dsh_message_role(event: _JSONEvent) -> object:
    role = event.get("role")
    message = event.get("message")
    if role is None and isinstance(message, dict):
        return message.get("role")
    return role


def _detect_cli_format(
    events: list[_JSONEvent], provider_type: str, command: list[str], provider_name: str,
) -> _CLIFormat | None:
    provider_type = provider_type.lower()
    if provider_type in ("claude", "codex", "dsh", "gemini", "agy"):
        return cast(_CLIFormat, provider_type)

    binary = PureWindowsPath(command[0]).stem.lower() if command else ""
    name = provider_name.lower().replace("-", "_").split("_", 1)[0]
    hints = {binary, name}
    if "gemini" in hints:
        return "gemini"
    if "agy" in hints:
        return "agy"
    arg_pairs = list(zip(command, command[1:]))
    if any(
        ("--output-format", mode) in arg_pairs or f"--output-format={mode}" in command
        for mode in ("json", "stream-json")
    ):
        return "claude"
    if "--json" in command:
        for hint in (binary, name):
            if hint in ("codex", "dsh"):
                return cast(_CLIFormat, hint)
        if ("--profile", "headless") in arg_pairs or "--profile=headless" in command:
            return "dsh"
        if "exec" in command:
            return "codex"

    for event in events:
        kind = event.get("type")
        item = event.get("item")
        if isinstance(kind, str) and kind.startswith(("thread.", "turn.", "item.")):
            return "codex"
        if isinstance(item, dict) and item.get("type") == "agent_message":
            return "codex"

    usage_blocks = list(_usage_blocks(events, "usage"))
    if usage_blocks and "codex" in hints:
        return "codex"
    if any(isinstance(event.get(key), dict) for event in events for key in ("token_usage", "metrics")) or any(
        {
            "prompt_tokens",
            "completion_tokens",
            "cached_tokens",
            "cached_input_tokens",
            "inputTokens",
            "outputTokens",
            "promptTokens",
            "completionTokens",
            "cachedTokens",
            "cachedInputTokens",
            "cacheReadInputTokens",
        }
        & usage.keys()
        for usage in usage_blocks
    ):
        return "dsh"
    if "dsh" not in hints and any(
        event.get("type") == "stream_event"
        or (isinstance(event.get("result"), str)
            and (event.get("type") == "result" or isinstance(event.get("usage"), dict)))
        for event in events
    ):
        return "claude"
    if usage_blocks:
        return "claude" if "claude" in hints else "dsh"
    if any(
        event.get("type") in _DSH_RESPONSE_TYPES or _dsh_message_role(event) == "assistant"
        or ("dsh" in hints and _dsh_response_text(event))
        for event in events
    ):
        return "dsh"
    return None


def _parse_claude_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    result = next((
        event for event in reversed(events)
        if event.get("type") == "result" or isinstance(event.get("result"), str)
    ), {})
    final_usage = result.get("usage")
    if isinstance(final_usage, dict):
        # The result includes usage already reported by earlier stream events.
        blocks = [final_usage]
    else:
        blocks = []
        for event in events:
            usage = event.get("usage")
            message = event.get("message")
            if not isinstance(usage, dict) and isinstance(message, dict):
                usage = message.get("usage")
            if isinstance(usage, dict):
                blocks.append(usage)

    cached = sum(_token_count(usage, "cache_read_input_tokens") for usage in blocks)
    prompt = cached + sum(
        _token_count(usage, "input_tokens") + _token_count(usage, "cache_creation_input_tokens")
        for usage in blocks
    )
    completion = sum(_token_count(usage, "output_tokens") for usage in blocks)
    result_text = result.get("result")
    text = file_text or (result_text if isinstance(result_text, str) else "") or stdout
    claude_error: str | None = None
    if result.get("is_error") is True:
        errors_val = result.get("errors")
        joined_errors = (
            "; ".join(item.strip() for item in errors_val if isinstance(item, str) and item.strip())
            if isinstance(errors_val, list)
            else ""
        )
        claude_error = (
            (result_text.strip() if isinstance(result_text, str) and result_text.strip() else "")
            or joined_errors
            or (str(result.get("error")).strip() if isinstance(result.get("error"), str) else "")
            or "claude reported an error"
        )
    return ParsedCLIOutput(text, prompt, completion, cached, structured=True, error=claude_error)


def _parse_codex_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    prompt = completion = cached = 0
    for usage in _usage_blocks(events, "usage"):
        prompt += _token_count(usage, "input_tokens")
        completion += _token_count(usage, "output_tokens")
        cached += _token_count(usage, "cached_input_tokens")

    if file_text is None:
        for event in reversed(events):
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    return ParsedCLIOutput(text, prompt, completion, cached, structured=True)
    return ParsedCLIOutput(file_text or stdout, prompt, completion, cached, structured=True)


def _text_from_parts(value: object) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for part in value:
        if isinstance(part, dict) and part.get("type", "text") == "text":
            part = part.get("text")
        if isinstance(part, str):
            parts.append(part)
    return "".join(parts)


def _dsh_response_text(event: _JSONEvent, *, review: bool = False) -> str:
    role = _dsh_message_role(event)
    if role is not None and role != "assistant":
        return ""
    if role is None and event.get("type") not in (None, *_DSH_RESPONSE_TYPES):
        return ""
    for key in _DSH_CONTENT_FIELDS:
        value = event.get(key)
        if isinstance(value, dict):
            value = value.get("content", value.get("text"))
        text = _review_text(value) if review else _text_from_parts(value)
        if text.strip():
            return text
    return ""


def _parse_dsh_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    prompt = completion = cached = 0
    for usage in _usage_blocks(events, *_DSH_USAGE_KEYS):
        prompt += _token_count(usage, "prompt_tokens", "input_tokens", "inputTokens", "promptTokens")
        completion += _token_count(usage, "completion_tokens", "output_tokens", "outputTokens", "completionTokens")
        cached += _token_count(
            usage,
            "cached_tokens",
            "cached_input_tokens",
            "cache_read_input_tokens",
            "cachedTokens",
            "cachedInputTokens",
            "cacheReadInputTokens",
        )

    text = next((text for event in reversed(events) if (text := _dsh_response_text(event))), "")
    return ParsedCLIOutput(text or file_text or stdout, prompt, completion, cached, structured=True)


def _parse_gemini_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    prompt = completion = cached = 0
    for event in events:
        stats = event.get("stats")
        models = stats.get("models") if isinstance(stats, dict) else None
        if isinstance(models, dict):
            for entry in models.values():
                tokens = entry.get("tokens") if isinstance(entry, dict) else None
                if isinstance(tokens, dict):
                    prompt += _token_count(tokens, "prompt", "input", "prompt_tokens")
                    completion += _token_count(tokens, "candidates", "output", "completion_tokens")
                    cached += _token_count(tokens, "cached", "cached_tokens")
    text = next(
        (
            val for event in reversed(events)
            for key in ("response", "result")
            if isinstance(val := event.get(key), str) and val.strip()
        ),
        "",
    )
    return ParsedCLIOutput(text or file_text or stdout, prompt, completion, cached, structured=True)


def _is_agy_stream_json_input(command: list[str], provider_name: str) -> bool:
    binary = PureWindowsPath(command[0]).stem.lower() if command else ""
    name = provider_name.lower().replace("-", "_").split("_", 1)[0]
    if "agy" not in {binary, name}:
        return False
    arg_pairs = list(zip(command, command[1:]))
    return ("--input-format", "stream-json") in arg_pairs or "--input-format=stream-json" in command


def _encode_stdin_prompt(command: list[str], provider_name: str, prompt: str) -> str:
    if not _is_agy_stream_json_input(command, provider_name):
        return prompt
    stripped = prompt.strip()
    if stripped.startswith("{"):
        parsed = _json_object(stripped)
        if parsed is not None and parsed.get("event") == "user" and isinstance(parsed.get("message"), dict):
            return prompt if prompt.endswith("\n") else prompt + "\n"
    return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"


def _parse_agy_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    stream_payloads = [
        res for event in events
        if event.get("event") == "result" and isinstance(res := event.get("result"), dict)
    ]
    payload: _JSONEvent | None = stream_payloads[-1] if stream_payloads else None
    if payload is None:
        for event in reversed(events):
            if any(key in event for key in ("response", "status", "denied_actions", "usage")):
                payload = event
                break

    usage_block = payload.get("usage") if isinstance(payload, dict) else None
    if isinstance(usage_block, dict):
        prompt = _token_count(usage_block, "input_tokens", "prompt_tokens")
        completion = _token_count(usage_block, "output_tokens", "completion_tokens")
        cached = _token_count(usage_block, "cache_read_tokens", "cache_read_input_tokens", "cached_tokens")
    else:
        prompt = completion = cached = 0
        for usage in _usage_blocks(events, "usage"):
            prompt += _token_count(usage, "input_tokens", "prompt_tokens")
            completion += _token_count(usage, "output_tokens", "completion_tokens")
            cached += _token_count(usage, "cache_read_tokens", "cache_read_input_tokens", "cached_tokens")

    text = ""
    if isinstance(payload, dict):
        resp = payload.get("response")
        if isinstance(resp, str) and resp.strip():
            text = resp
    if not text:
        text = next(
            (
                val for event in reversed(events)
                for key in ("response", "result")
                if isinstance(val := event.get(key), str) and val.strip()
            ),
            "",
        )

    error: str | None = None
    has_envelope = isinstance(payload, dict) and any(
        key in payload for key in ("response", "status", "denied_actions")
    )
    if isinstance(payload, dict):
        status_val = payload.get("status")
        if isinstance(status_val, str) and status_val.upper() == "ERROR":
            error = str(payload.get("error") or "agy returned ERROR status")
        else:
            denied = payload.get("denied_actions")
            if isinstance(denied, list) and denied and not text.strip():
                names: list[str] = []
                for item in denied:
                    if isinstance(item, dict):
                        label = item.get("action") or item.get("display_name") or "unknown"
                        names.append(str(label))
                    else:
                        names.append(str(item))
                error = f"agy denied actions: {', '.join(names)}"

    out_text = (text or file_text or "") if has_envelope else (text or file_text or stdout)
    return ParsedCLIOutput(out_text, prompt, completion, cached, structured=True, error=error)


_ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


_PLAIN_TAG = re.compile(r'\[([^"\[\]{}\r\n`~]*)\]')


def _plain_diagnostics(raw: str) -> tuple[str, str]:
    """Return classification text and a separate, quota-only view with exact wait tags."""
    plain = _ANSI_CSI.sub("", raw)

    def wait_only(tag: re.Match[str]) -> str:
        content = tag[1].strip()
        return content if quota_parser._RELATIVE_DURATION_RE.fullmatch(content) else ""

    # A duration can itself contain a status code (e.g. "retry after 429s").
    # Classify the diagnostic without durations, then resolve time from the full quota view.
    diagnostic = quota_parser._RELATIVE_DURATION_RE.sub("", _PLAIN_TAG.sub(" ", plain))
    return diagnostic.strip(), _PLAIN_TAG.sub(wait_only, plain).strip()


def _review_documents(raw: str) -> tuple[list[object], bool]:
    """Decode standalone JSON records, tracking nesting even on diagnostic lines."""
    decoder = json.JSONDecoder(object_pairs_hook=unique_transport_object)
    documents: list[object] = []
    damaged = False
    cursor = depth = 0
    fence = ""
    while cursor < len(raw):
        end = raw.find("\n", cursor)
        if end < 0:
            end = len(raw)
        line = raw[cursor:end].strip(" \t\r")
        start, cursor = cursor, end + 1
        if not line:
            continue
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
            continue
        if not depth and line.startswith(("{", "[")):
            while raw[start] in " \t\r":
                start += 1
            try:
                value, stop = decoder.raw_decode(raw, start)
            except (ValueError, RecursionError):
                # A balanced log tag is noise. An open container owns subsequent lines.
                pass
            else:
                if stop > end:
                    end = raw.find("\n", stop)
                    if end < 0:
                        end = len(raw)
                    cursor = end + 1
                line = raw[stop:end].strip(" \t\r")
                if not line:
                    documents.append(value)
                    continue
        damaged = True
        # No value on a prefixed or broken line can itself provide evidence.
        # Count structural delimiters outside strings to find the next record.
        quoted = escaped = False
        # A terminal color control is not an opening JSON array.
        line = _ANSI_CSI.sub("", line)
        for i, char in enumerate(line):
            if escaped:
                escaped = False
            elif quoted and char == "\\":
                escaped = True
            elif char == '"':
                quoted = not quoted
            elif not quoted:
                if char in "{[":
                    depth += 1
                elif char in "]}":
                    depth = max(0, depth - 1)
                elif char in "`~" and line.startswith(char * 3, i):
                    fence = char * (len(line[i:]) - len(line[i:].lstrip(char)))
                    break
    return documents, damaged


def parse_cli_output_and_usage(
    stdout: str,
    stderr: str,
    output_file_text: str | None,
    *,
    provider_type: str,
    command: list[str],
    provider_name: str,
    review: bool = False,
    truncated: bool = False,
) -> ParsedCLIOutput:
    """Extract response text and usage from CLI JSON or JSONL stdout.

    Malformed records are skipped. Claude and Codex prefer a nonblank output
    file. DSH prefers its final assistant message. Plain stdout is returned
    verbatim with zero usage. The caller retains stderr for diagnostics.
    """
    if not review:
        event = _json_object(stdout)
        events = [event] if event is not None else [
            event for line in stdout.split("\n") if (event := _json_object(line)) is not None
        ]
        if not events:
            return ParsedCLIOutput(stdout)
    else:
        # A partial JSON document must never turn an embedded result into a verdict.
        # With a truncated capture only intact usage and failure records are useful.
        docs, damaged = _review_documents(stdout)
        events = [doc for doc in docs if isinstance(doc, dict)]
        damaged = damaged or len(events) != len(docs)
        if not events:
            # Arrays are structured even when they contain only numbers.
            plain, _ = _plain_diagnostics(stdout)
            structured = bool(docs or re.search(r"[\[{]|`{3,}|~{3,}", plain))
            return ParsedCLIOutput(stdout, structured=structured)
        driver = _detect_cli_format(events, provider_type, command, provider_name)
        dsh_input = driver == "dsh"
        # Noise disables the verdict, not metering. Require a provider-specific
        # marker before trusting a generic result embedded between unrelated logs.
        if (damaged and not truncated and driver == "claude" and len(events) == 1
                and events[0].get("type") == "result" and "is_error" not in events[0]
                and "subtype" not in events[0] and not events[0].get("error")
                and _detect_cli_format([], provider_type, command, provider_name) is None):
            return ParsedCLIOutput(stdout, structured=True)
        # A verdict is user-controlled data, never a source of billing or provider errors.
        verdict_fields = {"repair_contract", "target_id", "candidate_id", "review_id", "reviewer", "verdict", "summary",
                          "confidence", "blocking_issues", "issue_checks", "change_checks", "delta_result",
                          "deferred_items", "resolved_deferral_ids", "nitpicks", "escalate_reason", "known_limitations"}
        envelopes = [e for e in events if (verdict_fields.isdisjoint(e)
                     or e.get("type") in ("turn.failed", "error", "rate_limit_event")
                     and (verdict_fields - {"summary"}).isdisjoint(e)) and (
            e.get("type") in _KNOWN_STREAM_BENIGN_TYPES or e.get("event") in _KNOWN_AGY_EVENTS
            or e.get("role") == "assistant" or "response" in e or "result" in e
            or (dsh_input and any(k in e for k in ("content", "message", "text")))
            or e.get("type") in ("progress", "stream_event") or _dsh_message_role(e) == "assistant"
            or "error" in e or "errors" in e or "token_usage" in e or "metrics" in e
            or (e.keys() == {"usage"} and (len(events) > 1 or truncated))
            or (dsh_input and e.get("type") in _DSH_USAGE_KEYS and "usage" in e)
            or (driver == "gemini" and isinstance(e.get("stats"), dict))
        )]
        bare = len(envelopes) != len(events)
        if not envelopes:
            return ParsedCLIOutput(stdout, structured=True)
        events = envelopes

    file_text = output_file_text if output_file_text and output_file_text.strip() else None
    output_format = _detect_cli_format(events, provider_type, command, provider_name)
    parsers = {"claude": _parse_claude_output, "codex": _parse_codex_output, "dsh": _parse_dsh_output,
               "gemini": _parse_gemini_output, "agy": _parse_agy_output}
    completed_events = events
    if review and output_format == "codex":
        completed_events = [record for record in events if record.get("type") not in ("item.started", "item.updated")]
    parsed = (parsers[output_format](completed_events, file_text, stdout)
              if output_format else ParsedCLIOutput(stdout))
    if not review:
        return parsed

    error = _review_transport_failure(events, output_format)
    if error:
        return replace(parsed, text="", structured=True, error=error)
    if bare or damaged or truncated:
        return replace(parsed, text=stdout, structured=True, error=None)

    # Usage covers the whole invocation. Choose the last answer *including*
    # an empty turn, which must never inherit an earlier message or output file.
    answer = _final_review_text(events, output_format)
    return replace(parsed, text=answer, structured=True) if answer is not None else parsed


_REVIEW_COMPLETE = ("completed", "complete", "success", "succeeded", "ok", "done")


def _finished_answer(data: _JSONEvent) -> bool:
    return (data.get("role", "assistant") == "assistant"
            and data.get("event") in (None, "response", "agent_message", "item.completed", *_DSH_RESPONSE_TYPES)
            and str(data.get("status", "completed")).casefold() in _REVIEW_COMPLETE
            and data.get("stop_reason") in (None, "end_turn", "stop_sequence", "stop")
            and data.get("finish_reason") in (None, "end_turn", "stop_sequence", "stop", "STOP")
            and not (data.get("error") or data.get("errors") or data.get("is_error")))


def _review_text(value: object) -> str:
    """All pieces of a composite verdict must have the same trusted provenance."""
    if isinstance(value, list):
        for part in value:
            if isinstance(part, str):
                continue
            if (not isinstance(part, dict) or part.get("type", "text") != "text"
                    or not isinstance(part.get("text"), str) or not _finished_answer(part)):
                return ""
    return _text_from_parts(value)


def _review_source(record: _JSONEvent, driver: _CLIFormat | None) -> bool:
    """A role label does not turn a tool or progress event into an answer."""
    kind = record.get("type")
    non_answer = ("tool_call", "tool_result", "tool", "tool_output", "system", "user")
    if kind in non_answer or record.get("event") in non_answer:
        return False
    if not _finished_answer(record):
        return False
    if driver == "dsh":
        if kind not in (None, *_DSH_RESPONSE_TYPES):
            return False
        for field in _DSH_CONTENT_FIELDS:
            nested = record.get(field)
            if isinstance(nested, dict):
                if not _finished_answer(nested) or nested.get("type") not in (None, *_DSH_RESPONSE_TYPES):
                    return False
    elif driver == "codex":
        item = record.get("item")
        if isinstance(item, dict) and item.get("type") == "agent_message":
            return kind == "item.completed" and _finished_answer(item)
    elif driver == "claude" and kind == "result":
        return record.get("subtype", "success") == "success"
    elif driver in ("agy", "gemini"):
        if kind not in _AGY_RESULT_TYPES:
            return False
        if record.get("event") == "result":
            body = record.get("result")
            return isinstance(body, dict) and _finished_answer(body) and body.get("type") in _AGY_RESULT_TYPES
    return True


def _final_review_text(events: list[_JSONEvent], driver: _CLIFormat | None) -> str | None:
    answer = None
    turn_closed = False
    for record in events:
        kind = record.get("type")
        if driver == "claude" and kind == "system" and record.get("subtype") == "task_summary":
            continue
        if not _review_source(record, driver):
            # Standalone progress/usage must not erase an independently completed answer.
            if (kind not in ("progress", "usage", "metrics", "token_usage")
                    or any(k in record for k in ("content", "text", "message", "result", "response"))):
                answer = ""
            continue
        if driver == "codex":
            item = record.get("item")
            if kind in ("thread.started", "turn.started"):
                answer = ""
                turn_closed = False
            elif kind == "turn.completed":
                if turn_closed:
                    answer = ""
                turn_closed = True
            elif (kind == "item.completed" and isinstance(item, dict)
                  and item.get("type") == "agent_message"):
                answer = _review_text(item.get("text"))
                turn_closed = False
        elif driver == "dsh":
            role = _dsh_message_role(record)
            if role not in (None, "assistant"):
                answer = ""
            elif role == "assistant" or kind in _DSH_RESPONSE_TYPES or (
                    kind is None and any(k in record for k in ("result", "message", "text", "content"))):
                answer = _dsh_response_text(record, review=True)
        elif driver in ("agy", "gemini"):
            event = record.get("event")
            body = record.get("result") if event == "result" else record
            if event in ("init", "step_update"):
                answer = ""
            elif isinstance(body, dict) and ("response" in body or event == "result"
                                            or (driver == "agy" and "status" in body)):
                answer = _review_text(body.get("response"))
            elif driver == "gemini" and "result" in record:
                answer = _review_text(record["result"])
        elif driver == "claude":
            if kind == "result":
                answer = _review_text(record.get("result"))
            elif kind in ("user", "assistant", "stream_event"):
                answer = ""  # A new stream invalidates the previous completed turn.
    return answer


def _review_transport_failure(events: list[_JSONEvent], driver: _CLIFormat | None) -> str:
    """Classify terminal states before reading a verdict. Keep only provider diagnostics."""
    failures = []
    pending_turn = False
    pending_message = False
    item_error = ""
    ok = _REVIEW_COMPLETE
    errors = ("error", "failed", "cancelled", "incomplete", "aborted", "rejected")
    for record in events:
        kind = record.get("type")
        if kind in ("tool_call", "tool_result"):
            continue
        outer_state = str(record.get("status", "")).casefold()
        wrapped = record.get("event") == "result"
        if (wrapped or kind in ("turn.completed", "item.completed", *_DSH_RESPONSE_TYPES)
                or (kind is None and (_dsh_message_role(record) == "assistant"
                    or any(k in record for k in ("content", "text", "response"))
                    or (driver == "dsh" and any(k in record for k in ("message", "result")))))):
            if (("status" in record and outer_state not in ok) or record.get("error")
                    or (wrapped and (record.get("errors") or record.get("is_error") or record.get("denied_actions")
                                    or record.get("stop_reason") not in (None, "end_turn", "stop_sequence", "stop")))):
                failures.append(json.dumps({k: record[k] for k in ("type", "status", "error", "code")
                                            if k in record}, ensure_ascii=True))
        for field in ("message", "result"):
            inner = record.get(field)
            if not isinstance(inner, dict) or not ("content" in inner or "role" in inner or "text" in inner):
                continue
            role = inner.get("role", record.get("role", "assistant"))
            if role != record.get("role", role) or (field == "result" and role != "assistant"):
                failures.append("Mismatched message role")
            parts = inner.get("content")
            tool_step = (driver == "claude" and kind == "assistant" and field == "message"
                         and inner.get("stop_reason") == "tool_use" and isinstance(parts, list)
                         and any(isinstance(part, dict) and part.get("type") == "tool_use" for part in parts))
            if (inner.get("error") or inner.get("is_error")
                    or (not tool_step and inner.get("stop_reason") not in (None, "end_turn", "stop_sequence", "stop"))
                    or str(inner.get("status", "completed")).casefold() not in ok):
                failures.append(json.dumps({k: inner[k] for k in ("error", "status", "code") if k in inner}))
        item = record.get("item") if kind in ("item.started", "item.updated", "item.completed") else None
        if isinstance(item, dict):
            if item.get("type") == "error":
                item_error = json.dumps({k: item[k] for k in ("error", "code", "message") if k in item}) or "CLI item failed"
                continue
            if item.get("type") != "agent_message":
                continue
            pending_message = kind != "item.completed"
            if item.get("status", "completed") not in ok or item.get("error"):
                if not pending_message:
                    failures.append("Assistant message did not complete")
            continue
        if kind == "turn.started":
            pending_turn = True
            continue
        if kind == "turn.completed":
            pending_turn = False
            item_error = ""  # Completed turns can contain nonterminal CLI notices.
        if kind == "rate_limit_event":
            if _event_error_excerpt(record):
                failures.append(json.dumps(record, ensure_ascii=True))
            continue
        body = record.get("result") if record.get("event") == "result" else record
        if not isinstance(body, dict):
            failures.append("Invalid provider result")
            continue
        status = str(body.get("status", "")).lower()
        detail = body.get("error") or body.get("errors")
        failed = (bool(detail) or body.get("is_error") is True or kind in ("turn.failed", "error")
                  or (record.get("event") == "result" and status != "success")
                  or status in errors or str(body.get("subtype", "")).startswith("error")
                  or body.get("stop_reason") not in (None, "end_turn", "stop_sequence", "stop")
                  or bool(body.get("denied_actions")) or body.get("isApiErrorMessage"))
        if failed:
            # Quota parsing needs structured reset fields. Never copy an assistant answer,
            # tool output or usage block into the set of quota signals.
            signal = {k: body[k] for k in ("type", "error", "errors", "code", "status", "rate_limits",
                                          "retry_after_timestamp", "retry_after", "details") if k in body}
            if kind in ("status", "error", "turn.failed", "result") and isinstance(body.get("message"), str):
                signal["message"] = body["message"]
            result = body.get("result")
            if (not detail and kind == "result" and isinstance(result, str)
                    and not result.lstrip().startswith(("{", "[", "```"))):
                signal["message"] = result
            failures.append(json.dumps(signal, ensure_ascii=True))
    if pending_turn or pending_message:
        failures.append("Incomplete assistant turn")
    if item_error:
        failures.append(item_error)
    return "\n".join(failures).encode("utf8", "backslashreplace").decode("utf8")


def _extract_error_strings(value: object) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, dict):
        parts: list[str] = []
        for key in ("message", "error", "detail", "reason", "status"):
            if isinstance(v := value.get(key), str) and v.strip():
                parts.append(v.strip())
        return parts
    if isinstance(value, list):
        parts = []
        for item in value:
            parts.extend(_extract_error_strings(item))
        return parts
    return []


def _event_error_excerpt(event: _JSONEvent) -> str:
    kind = event.get("type")
    name = event.get("event")

    if kind == "result" and (
        event.get("is_error") is True
        or str(event.get("subtype", "")).startswith("error")
        or isinstance(event.get("error"), str)
    ):
        parts = _extract_error_strings(event.get("result")) + _extract_error_strings(event.get("errors")) + _extract_error_strings(event.get("error"))
        return "; ".join(dict.fromkeys(parts))
    if kind == "assistant" and (event.get("error") or event.get("isApiErrorMessage")):
        parts = _extract_error_strings(event.get("error"))
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(t := block.get("text"), str) and t.strip():
                    parts.append(t.strip())
        return "; ".join(dict.fromkeys(parts))
    if kind == "rate_limit_event":
        info = event.get("rate_limit_info")
        if isinstance(info, dict) and str(info.get("status", "")).lower() not in ("allowed", "allowed_warning", "ok", ""):
            return json.dumps(info, ensure_ascii=False)
        return ""

    if name == "result" or ("status" in event and any(k in event for k in ("response", "error", "denied_actions"))):
        body = event.get("result") if name == "result" else event
        if isinstance(body, dict):
            if str(body.get("status", "")).upper() != "SUCCESS":
                parts = _extract_error_strings(body.get("error")) or _extract_error_strings(body.get("status"))
                return "; ".join(parts)
            denied = body.get("denied_actions")
            if isinstance(denied, list) and denied:
                return f"agy denied actions: {len(denied)}"
        return ""

    if kind in ("turn.failed", "error"):
        parts = _extract_error_strings(event.get("message")) + _extract_error_strings(event.get("error"))
        return "; ".join(dict.fromkeys(parts))
    if kind == "status" and str(event.get("status", "")).lower() in ("error", "failed"):
        parts = _extract_error_strings(event.get("message")) + _extract_error_strings(event.get("error"))
        return "; ".join(dict.fromkeys(parts))
    if kind == "item.completed" and isinstance(item := event.get("item"), dict) and item.get("type") == "error":
        return "; ".join(_extract_error_strings(item.get("message")) + _extract_error_strings(item.get("error")))

    if "error" in event or "errors" in event:
        parts = _extract_error_strings(event.get("error")) + _extract_error_strings(event.get("errors"))
        return "; ".join(dict.fromkeys(parts))
    return ""


_KNOWN_STREAM_BENIGN_TYPES = (
    "system", "user", "assistant", "result", "rate_limit_event",
    "thread.started", "turn.started", "turn.completed", "turn.failed",
    "item.started", "item.updated", "item.completed", "error",
    "session", "status", "tool_call", "tool_result", "step_start", "step_finish",
    "text", "message", "assistant_message", "final", "done",
)
_KNOWN_AGY_EVENTS = ("init", "step_update", "result")


def _rate_limit_haystack(stdout_text: str, stderr_text: str) -> str:
    """Filter benign JSONL stream events from rate-limit matching while preserving errors and plain text."""
    pieces: list[str] = []
    if stderr_text:
        pieces.append(stderr_text)
    if not stdout_text:
        return "\n".join(pieces)

    doc = _json_object(stdout_text)
    if doc is not None:
        err = _event_error_excerpt(doc)
        if err:
            pieces.append(err)
        elif doc.get("type") not in _KNOWN_STREAM_BENIGN_TYPES and doc.get("event") not in _KNOWN_AGY_EVENTS and "status" not in doc:
            pieces.append(stdout_text)
        return "\n".join(pieces)

    lines = stdout_text.splitlines()
    for index, line in enumerate(lines):
        event = _json_object(line)
        if event is None:
            # When 16 MiB capture trimmed the head of a JSONL stream, skip a truncated partial first JSON line.
            if (
                index == 0
                and len(lines) > 1
                and line.rstrip().endswith("}")
                and any(_json_object(candidate) is not None for candidate in lines[1:5])
            ):
                continue
            if line:
                pieces.append(line)
            continue
        err = _event_error_excerpt(event)
        if err:
            pieces.append(err)
        elif (
            event.get("type") not in _KNOWN_STREAM_BENIGN_TYPES
            and event.get("event") not in _KNOWN_AGY_EVENTS
            and not ("status" in event and any(k in event for k in ("response", "error", "denied_actions")))
        ):
            pieces.append(line)
    return "\n".join(pieces)


class _TailBuffer:
    """Bounded byte buffer keeping the newest ``limit`` bytes cleanly aligned on UTF-8 lead bytes."""

    def __init__(self, limit: int) -> None:
        self._limit = max(0, limit)
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self.truncated = False

    def append(self, chunk: bytes) -> None:
        if not chunk or self._limit == 0:
            return
        if len(chunk) >= self._limit:
            self._chunks.clear()
            self._chunks.append(chunk[-self._limit:])
            self._size = self._limit
            self.truncated = True
            return
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self._limit:
            head = self._chunks[0]
            excess = self._size - self._limit
            if len(head) <= excess:
                self._chunks.popleft()
                self._size -= len(head)
            else:
                self._chunks[0] = head[excess:]
                self._size -= excess
            self.truncated = True

    def decode(self, *, errors: str = "replace") -> str:
        if not self._chunks:
            return ""
        data = b"".join(self._chunks)
        if self.truncated:
            drop = 0
            while drop < 3 and drop < len(data) and 0x80 <= data[drop] <= 0xBF:
                drop += 1
            if drop:
                data = data[drop:]
        text = data.decode("utf-8", errors=errors)
        while len(text.encode("utf-8")) > self._limit and text:
            text = text[1:]
        return text


_RETRY_AFTER_RE = re.compile(
    r"(?:retry|try again|wait|reset)\s*(?:after|in)?\s*(\d+)\s*"
    r"(milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m)\b",
    re.IGNORECASE,
)


def parse_retry_after_seconds(text: str) -> float | None:
    match = _RETRY_AFTER_RE.search(text)
    if not match:
        return None
    if len(match.group(1)) > 18:  # Not representable as a practical reset time.
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if unit == "ms" or unit.startswith("millisecond"):
        return amount / 1000
    if unit.startswith("m"):
        return float(amount * 60)
    return float(amount)


def subprocess_tree_options() -> dict[str, int | bool]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


_TASKKILL_TIMEOUT_SEC = 0.75


def _taskkill(pid: int, *, timeout: float | None = None) -> bool:
    result = subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0


def kill_process_tree(pid: int) -> None:
    """Force-terminate a subprocess and all descendant processes (critical on Windows worktrees)."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        _taskkill(pid)
    else:
        try:
            os.killpg(pid, getattr(signal, "SIGKILL", 9))
        except (ProcessLookupError, PermissionError):
            pass


_SAFE_MODEL_NAME_RE = re.compile(r"[A-Za-z0-9._:/+][A-Za-z0-9._:/+-]*")
_SAFE_EFFORT_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_UNSAFE_WIN_BATCH_CHARS = frozenset("\r\n\x00&|<>^%;!")
_WHICH_LOCK = threading.RLock()
MAX_CAPTURE_BYTES = 16 * 1024 * 1024
POST_KILL_WAIT_SEC = 2.0


def _windows_batch_arg_error(cmd: list[str]) -> str | None:
    """Return an error string if ``cmd`` invokes a Windows .cmd/.bat file with unsafe arguments."""
    if sys.platform != "win32" or not cmd or not cmd[0].lower().endswith((".cmd", ".bat")):
        return None
    for arg in cmd[1:]:
        if any(ch in _UNSAFE_WIN_BATCH_CHARS for ch in arg):
            return (
                f"Refusing to pass unsafe batch metacharacter or newline to '{cmd[0]}'; "
                'configure prompt_via = "stdin" instead.'
            )
        if '"' in arg:
            if arg.count('"') % 2 != 0 or any(ch.isspace() or ch in ("(", ")") for ch in arg):
                return (
                    f"Refusing to pass unsafe quoted argument to Windows batch script '{cmd[0]}'; "
                    'configure prompt_via = "stdin" instead.'
                )
        elif ("(" in arg or ")" in arg) and not any(ch in (" ", "\t") for ch in arg):
            return (
                f"Refusing to pass unquoted parenthesis to Windows batch script '{cmd[0]}'; "
                'configure prompt_via = "stdin" instead.'
            )
    return None


def _which_without_curdir(binary: str, env: Mapping[str, str] | None = None) -> str | None:
    """Search absolute PATH directories for ``binary`` without checking the current working directory."""
    env_map = env if env is not None else os.environ
    raw_path = env_map.get("PATH", "")
    if not raw_path:
        return None
    clean_dirs = [
        entry
        for entry in raw_path.split(os.pathsep)
        if entry and os.path.isabs(entry.strip('"'))
    ]
    if not clean_dirs:
        return None
    joined_path = os.pathsep.join(clean_dirs)
    if sys.platform != "win32":
        return shutil.which(binary, path=joined_path)
    with _WHICH_LOCK:
        had_guard = "NoDefaultCurrentDirectoryInExePath" in os.environ
        if not had_guard:
            os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
        try:
            return shutil.which(binary, path=joined_path)
        finally:
            if not had_guard:
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)


async def terminate_and_reap_process(
    proc: asyncio.subprocess.Process,
    finished: asyncio.Future[object],
    post_kill_wait_sec: float = POST_KILL_WAIT_SEC,
    job: _WindowsJob | None = None,
) -> None:
    """Kill subprocess tree and bound post-kill pipe draining so leaked grandchildren never hang."""
    if job is not None:
        try:
            job.terminate()
        except OSError:
            job = None
    pid = getattr(proc, "pid", None)
    if job is None and isinstance(pid, int) and pid > 0:
        if sys.platform != "win32":
            kill_process_tree(pid)
        elif proc.returncode is not None:
            # taskkill cannot discover descendants after the root exits.
            logging.getLogger(__name__).warning("PID %s exited. Descendant termination could not be verified.", pid)
        else:
            started = time.monotonic()
            try:
                stopped = _taskkill(pid, timeout=min(post_kill_wait_sec, _TASKKILL_TIMEOUT_SEC))
            except (OSError, subprocess.TimeoutExpired):
                stopped = False
            if not stopped:
                # Preserve cancellation, timeout or pipe errors if the fallback tool is unavailable.
                logging.getLogger(__name__).warning(
                    "taskkill failed for PID %s. Descendant termination could not be verified.", pid,
                )
                try:
                    proc.kill()
                except OSError:
                    pass
            # Include taskkill startup and execution in the cleanup budget.
            post_kill_wait_sec = max(0.0, post_kill_wait_sec - (time.monotonic() - started))
    if not finished.done():
        try:
            await asyncio.wait_for(asyncio.shield(finished), timeout=post_kill_wait_sec)
        except (asyncio.TimeoutError, Exception):
            pass
    if not finished.done() or getattr(proc, "returncode", None) is None:
        stdin = getattr(proc, "stdin", None)
        if stdin is not None:
            try:
                stdin.close()
            except OSError:
                pass
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except OSError:
                pass
        if not finished.done():
            finished.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(finished, return_exceptions=True), timeout=0.5)
            except asyncio.TimeoutError:
                pass


def format_command_template(
    template: list[str],
    *,
    model: str,
    workdir: Path,
    prompt_file: Path,
    output_file: Path,
    prompt: str = "",
    require_review_target: bool = False,
) -> list[str]:
    model, speed = split_speed(model)
    if speed and not _SAFE_EFFORT_RE.fullmatch(speed):
        raise ValueError(f"Invalid speed '{speed}' in model spec '{model}+{speed}'.")
    if speed and not any("{speed}" in token for token in template):
        raise ValueError(
            f"Model spec '{model}+{speed}' asks for speed '{speed}', but this provider's command has no "
            "{speed} placeholder (Codex: -c service_tier=\"{speed}\")."
        )
    if "@" in model:
        model_name, effort = model.split("@", 1)
        if not effort or not _SAFE_EFFORT_RE.fullmatch(effort):
            raise ValueError(f"Invalid effort '{effort}' in model spec '{model}'.")
    else:
        model_name, effort = model, ""
    if not model_name or not _SAFE_MODEL_NAME_RE.fullmatch(model_name):
        raise ValueError(f"Invalid model name '{model_name}' in model spec '{model}'.")
    prompt_arg = (
        prompt
        if len(prompt) <= 20_000
        else f"Read and follow the complete instructions in {prompt_file}."
    )
    mapping = {
        "model": model,
        "model_name": model_name,
        "effort": effort,
        "speed": speed,
        "workdir": str(workdir),
        "prompt_file": str(prompt_file),
        "output_file": str(output_file),
        "package_root": str(RESOURCE_ROOT),
        "prompt": prompt_arg,
    }
    placeholder_re = re.compile(r"\{(" + "|".join(re.escape(k) for k in mapping) + r")\}")
    rendered: list[str] = []
    retained: list[str] = []
    for token in template:
        if (not effort and "{effort}" in token) or (not speed and "{speed}" in token):
            if rendered and rendered[-1] in ("--effort", "-c", "--config"):
                rendered.pop()
                retained.pop()
            continue
        retained.append(token)
        rendered.append(placeholder_re.sub(lambda match: mapping[match.group(1)], token))
    if require_review_target:
        fields = {field for token in retained for field in placeholder_re.findall(token)}
        if not fields.intersection({"model", "model_name"}):
            raise ValueError("Command template cannot carry model")
        if effort and not fields.intersection({"effort", "model"}):
            raise ValueError("Command template cannot carry effort")
        if speed and "speed" not in fields:
            raise ValueError("Command template cannot carry speed")
    return rendered


def review_template_error(
    provider: ProviderConfig, model: str, *, workdir: Path, prompt_file: Path, output_file: Path, prompt: str,
) -> str | None:
    """Check target-specific arguments before reserving a metered review call."""
    base, speed = split_speed(model)
    name, at, effort = base.partition("@")
    if (not _SAFE_MODEL_NAME_RE.fullmatch(name)
            or at and (not _SAFE_EFFORT_RE.fullmatch(effort) or model.endswith("+"))
            or speed and not _SAFE_EFFORT_RE.fullmatch(speed)):
        return "Invalid review model spec"
    if provider.type == "http":
        if speed:
            return "HTTP review transport cannot carry speed"
        return None
    template = provider.command
    # A reviewer must never inherit tool auto-approval from a worker template.
    write_options = {"--yolo", "-y", "--allow-all-tools", "--allow-all", "--yes", "--yes-always",
                     "--full-auto", "--dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox"}
    write_options.update({"--no-sandbox", "--auto-approve", "--auto-edit", "--allow-all-paths"})
    if any(token.partition("=")[0] in write_options for token in template):
        return "Review target enables unattended writes"
    # Both shipped DSH patches read model and effort from VIBEBATON_MODEL.
    dsh_env = bool(template and PureWindowsPath(template[0]).stem.lower() == "dsh" and any(
        token == "--patch" and path.replace("\\", "/") in (
            "{package_root}/presets/dsh-headless-opencode-go.patch.yml",
            "{package_root}/presets/dsh-headless-deepseek.patch.yml",
        ) for token, path in zip(template, template[1:])
    ))
    if dsh_env and speed:
        return "DSH patch cannot carry speed"
    if dsh_env and effort and any(t.endswith("dsh-headless-deepseek.patch.yml") for t in template):
        from .model_catalog import _DSH_DEEPSEEK_EFFORTS

        supported = _DSH_DEEPSEEK_EFFORTS.get(name)
        if supported is not None and effort not in supported:
            return "Unsupported DeepSeek review effort"
    allowed = {"model", "model_name", "speed", "effort", "prompt", "prompt_file",
               "output_file", "package_root", "workdir"}
    for token in template:
        value = token.partition("=")[2] if token.startswith("-") and "=" in token else token
        if (token.count("{") != token.count("}") or
                (re.fullmatch(r"\{\s*\}", value) and (token != value or token != "{}"))):
            return "Invalid command placeholder"
        # Nested placeholders would leave a literal pair of braces after rendering.
        if re.search(r"\{\s*\{", token) or re.search(r"\{[a-zA-Z_]+\}\}", token):
            return "Invalid command placeholder"
        # JSON object keys are quoted. Bare fields must close and match exactly.
        for match in re.finditer(r"\{(?=\s*[^{}\s\"'])([^{}]*)(\}?)", token):
            if not match[2] or match[1] not in allowed:
                return "Invalid command placeholder"
    try:
        cmd = format_command_template(template, model=model, workdir=workdir, prompt=prompt,
                                      prompt_file=prompt_file, output_file=output_file, require_review_target=not dsh_env)
    except ValueError as exc:
        return str(exc)
    if not cmd or not cmd[0].strip():
        return "Empty command template"
    read_modes = {
        "--sandbox": {"read-only"}, "-s": {"read-only"},
        "--permission-mode": {"plan", "read-only"}, "--approval-mode": {"plan", "read-only"},
        "--mode": {"plan", "read-only"},
    }
    for i, token in enumerate(cmd):
        option, eq, value = token.partition("=")
        if option in write_options:
            return "Review target enables unattended writes"
        if token.startswith(("-s", "-c")) and len(token) > 2:
            option, eq, value = token[:2], "=", token[2:].lstrip("=")
        if option in ("-c", "--config"):
            cfg = value if eq else (cmd[i + 1] if i + 1 < len(cmd) else "")
            key, _, policy = cfg.partition("=")
            if key.strip().casefold() == "sandbox_mode" and policy.strip(" \"'") != "read-only":
                return "Review target requests write access"
        if option not in read_modes:
            continue
        if not eq:
            value = cmd[i + 1] if i + 1 < len(cmd) else ""
        if option == "--sandbox" and "--mode" in cmd and (not value or value.startswith("-")):
            continue  # AGY uses a standalone --sandbox with --mode plan.
        if value.casefold() not in read_modes[option]:
            return "Review target requests write access"
    cmd[0] = resolve_cli_binary(cmd[0]) or cmd[0]
    return _windows_batch_arg_error(cmd) or dsh_effort_error(provider, model)


def resolve_cli_binary(binary: str) -> str | None:
    """Resolve a CLI binary name/path; on Windows, prefer a newer Codex Desktop bundled CLI over a stale PATH binary."""
    if not binary:
        return None
    is_explicit_path = Path(binary).is_absolute() or "/" in binary or "\\" in binary
    if is_explicit_path:
        explicit = Path(binary)
        if explicit.is_file():
            return str(explicit.resolve())
        found_explicit = shutil.which(binary)
        if found_explicit and Path(found_explicit).is_file():
            return str(Path(found_explicit).resolve())
        return None

    found = _which_without_curdir(binary)
    if sys.platform == "win32" and binary.lower() in ("codex", "codex.exe"):
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            codex_bins = sorted(
                (p for p in Path(local_app).glob("OpenAI/Codex/bin/*/codex.exe") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if codex_bins:
                newest = codex_bins[0]
                if not found or newest.stat().st_mtime > Path(found).stat().st_mtime:
                    return str(newest)
    if found is None and binary.lower() in ("agy", "agy.exe"):
        if sys.platform == "win32":
            candidates = []
            local_app = os.environ.get("LOCALAPPDATA")
            if local_app:
                candidates.append(Path(local_app) / "agy" / "bin" / "agy.exe")
            candidates.append(Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
        else:
            candidates = [Path.home() / ".local" / "bin" / "agy"]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return found


def check_provider_binary(provider: ProviderConfig) -> dict[str, str | bool]:
    """Check whether the provider's configured CLI binary exists in PATH."""
    if not provider.command:
        return {"provider": provider.name, "ok": False, "binary": "", "resolved": "", "detail": "Empty command template"}
    binary = provider.command[0]
    resolved = resolve_cli_binary(binary)
    return {
        "provider": provider.name,
        "ok": resolved is not None,
        "binary": binary,
        "resolved": resolved or "",
        "detail": "Ready" if resolved else f"Binary '{binary}' not found in PATH",
    }


def dsh_effort_error(provider: ProviderConfig, model: str) -> str | None:
    """A clear error when a command that loads the shipped DSH patch file asks for an effort that file does
    not define for the model; None otherwise. Uses only repository data, so it also guards Pro-mode and
    command-line runs that never saw the model catalog."""
    from . import model_catalog

    if not any(model_catalog.DSH_PATCH_FILE in token for token in provider.command):
        return None
    model_name, _, effort = split_speed(model)[0].partition("@")
    known = model_catalog._dsh_patch_efforts()
    if not effort or model_name not in known or effort in known[model_name]:
        return None
    allowed = ", ".join(known[model_name]) or "none"
    return (f"DSH model '{model_name}' does not support thinking effort '{effort}' "
            f"(supported: {allowed}; see presets/{model_catalog.DSH_PATCH_FILE}).")


async def _start_cli_process(
    cmd: list[str], workdir: Path, env: dict[str, str], use_stdin: bool, managed_job: _WindowsJob | None,
) -> tuple[asyncio.subprocess.Process, _WindowsJob | None]:
    """Return the running process and its job. The assistant owns its own launch and job lifetime."""
    options = subprocess_tree_options()
    job = None
    if sys.platform == "win32" and managed_job is None:
        with suppress(OSError, AttributeError):
            job = _WindowsJob()
    if job is not None:
        options["creationflags"] |= _CREATE_SUSPENDED
    assigned = False
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workdir),
            env=env,
            stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **options,
        )
        if job is not None:
            assigned = await _resume_job_child(job, proc, POST_KILL_WAIT_SEC)
        return proc, job if assigned else managed_job
    finally:
        if job is not None and not assigned:
            job.release()


async def run_provider_cli(
    provider: ProviderConfig,
    *,
    model: str,
    prompt: str,
    workdir: Path,
    prompt_file: Path,
    output_file: Path,
    default_stall_timeout: int = 300,
    default_hard_timeout: int = 1800,
    extra_env: dict[str, str] | None = None,
    pricing_settings: PricingSettings | None = None,
    recover_startup_errors: bool = False,
    review_startup: bool = False,
    live_file: Path | None = None,
    on_stdout_chunk: Callable[[bytes], None] | None = None,
    _managed_job: _WindowsJob | None = None,
) -> CLIResult:
    """Execute a local CLI agent asynchronously with stdin prompt passing & stall protection.

    Scene routing can opt in to error results for command preparation and
    executable startup failures so routing can continue to the next target.
    ``live_file`` receives a copy of stdout as it arrives; failing to write it never affects the call.
    """
    effort_error = dsh_effort_error(provider, model)
    if effort_error:
        return CLIResult(status="error", exit_code=2, stdout="", stderr=effort_error, duration_sec=0.0, command=[])

    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text(prompt, encoding="utf-8")
    if output_file.exists():
        output_file.unlink()

    try:
        cmd = format_command_template(
            provider.command,
            model=model,
            workdir=workdir,
            prompt_file=prompt_file,
            output_file=output_file,
            prompt=prompt,
        )
    except ValueError as exc:
        if not recover_startup_errors:
            raise
        return CLIResult(status="error", exit_code=2, stdout="", stderr=str(exc), duration_sec=0.0, command=[])
    if not cmd:
        return CLIResult(
            status="error",
            exit_code=-1,
            stdout="",
            stderr=f"Provider '{provider.name}' has an empty command template",
            duration_sec=0.0,
            command=[],
        )

    # Resolve Windows .cmd / .bat shims (or newer bundled Codex Desktop binary) cleanly
    exe = cmd[0]
    resolved_exe = resolve_cli_binary(exe)
    if resolved_exe:
        cmd[0] = resolved_exe

    batch_err = _windows_batch_arg_error(cmd)
    if batch_err:
        return CLIResult(
            status="error",
            exit_code=2,
            stdout="",
            stderr=batch_err, failure_kind="template_error",
            duration_sec=0.0,
            command=cmd,
        )

    env = os.environ.copy()
    env.update(provider.env)
    if extra_env:
        env.update(extra_env)
    env["VIBEBATON_PROMPT_FILE"] = str(prompt_file)
    env["VIBEBATON_OUTPUT_FILE"] = str(output_file)
    env["VIBEBATON_MODEL"] = model
    env["VIBEBATON_PROVIDER"] = provider.name
    env.setdefault("VIBEBATON_SESSION_ID", str(uuid.uuid4()))

    stall_limit = provider.stall_timeout_sec or default_stall_timeout
    hard_limit = provider.hard_timeout_sec or default_hard_timeout
    start = time.monotonic()

    try:
        proc, job = await _start_cli_process(cmd, workdir, env, provider.prompt_via == "stdin", _managed_job)
    except OSError as exc:
        if recover_startup_errors and (
            not os.path.isdir(workdir)
            or exc.filename == str(workdir)
            or exc.errno in (errno.ENOMEM, errno.EAGAIN, errno.EMFILE, errno.ENFILE)
        ):
            raise
        winerror = getattr(exc, "winerror", None)
        if (review_startup and not isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError))
                and exc.errno not in (errno.E2BIG, errno.ENAMETOOLONG, errno.ENOEXEC, errno.ENOTDIR, errno.ETXTBSY)
                and winerror not in (2, 3, 5, 193, 206, 216, 740)):
            raise
        if exc.errno in (errno.E2BIG, errno.ENAMETOOLONG) or winerror == 206:
            exit_code = 126
            detail = f'CLI command line or filename is too long (recommend prompt_via = "stdin"): {exc}'
        elif isinstance(exc, FileNotFoundError):
            exit_code = 127
            detail = f"CLI executable not found: {cmd[0]} ({exc})"
        elif recover_startup_errors:
            exit_code = 126
            detail = f"CLI executable could not start: {cmd[0]} ({exc})"
        else:
            raise
        return CLIResult(
            status="error",
            exit_code=exit_code,
            stdout="",
            stderr=detail, failure_kind="startup_error",
            duration_sec=time.monotonic() - start,
            command=cmd,
        )
    except ValueError as exc:
        if not recover_startup_errors or (review_startup and not any(
            marker in str(exc).lower() for marker in ("illegal environment", "embedded nul")
        )):
            raise
        return CLIResult(
            status="error",
            exit_code=126,
            stdout="",
            stderr=f"CLI executable could not start: {cmd[0]} ({exc})", failure_kind="startup_error",
            duration_sec=time.monotonic() - start,
            command=cmd,
        )

    async def send_prompt() -> None:
        if provider.prompt_via != "stdin" or proc.stdin is None:
            return
        stdin_payload = _encode_stdin_prompt(cmd, provider.name, prompt)
        try:
            proc.stdin.write(stdin_payload.encode("utf-8"))
            await proc.stdin.drain()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    stdout_chunks = _TailBuffer(MAX_CAPTURE_BYTES)
    stderr_chunks = _TailBuffer(MAX_CAPTURE_BYTES)
    last_activity = time.monotonic()
    live: BinaryIO | None = None
    live_bytes = 0

    def _close_live() -> None:
        nonlocal live
        if live is not None:
            stream, live = live, None
            try:
                stream.close()
            except OSError:
                pass

    def _write_live(chunk: bytes) -> None:
        nonlocal live_bytes
        keep = chunk[: max(MAX_LIVE_OUTPUT_BYTES - live_bytes, 0)]
        if live is None or not keep:
            return
        try:
            live.write(keep)
            live.flush()
            live_bytes += len(keep)
        except OSError:
            # The copy is best effort: stop writing it and let the call go on.
            _close_live()

    if live_file is not None:
        try:
            live_file.parent.mkdir(parents=True, exist_ok=True)
            live = open_gate_log(live_file, "ab")
            # Count what an undeleted earlier file already holds toward the limit.
            live_bytes = os.fstat(live.fileno()).st_size
        except OSError:
            _close_live()

    async def _drain(stream: asyncio.StreamReader | None, bucket: _TailBuffer) -> None:
        nonlocal last_activity
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                break
            bucket.append(chunk)
            last_activity = time.monotonic()
            if bucket is stdout_chunks:
                _write_live(chunk)
                if on_stdout_chunk is not None:
                    try:
                        on_stdout_chunk(chunk)
                    except Exception:
                        pass

    finished = asyncio.gather(send_prompt(), _drain(proc.stdout, stdout_chunks),
                              _drain(proc.stderr, stderr_chunks), proc.wait())

    timed_out = False
    stalled = False
    owns_job = job is not None and job is not _managed_job

    try:
        while not finished.done():
            await asyncio.sleep(0.1)
            if finished.done():
                break
            now = time.monotonic()
            if now - start > hard_limit:
                timed_out = True
                break
            if now - last_activity > stall_limit:
                stalled = True
                break
        if not timed_out and not stalled:
            await asyncio.shield(finished)
    except BaseException:
        # The pipes may have closed while we were polling. A background descendant can still be alive.
        if owns_job or not finished.done() or proc.returncode is None:
            await terminate_and_reap_process(proc, finished, job=job)
        raise
    else:
        if timed_out or stalled:
            await terminate_and_reap_process(proc, finished, job=job)
    finally:
        # Only after the child is reaped, so nothing it printed is lost and the file can be deleted.
        _close_live()
        if owns_job:
            job.release()

    duration = time.monotonic() - start
    invalid_utf8 = False
    errors = "strict" if review_startup else "replace"
    try:
        stdout_text = stdout_chunks.decode(errors=errors)
        out_file_text = output_file.read_text(encoding="utf-8", errors=errors) if output_file.exists() else None
    except UnicodeDecodeError:
        # Preserve the distinction between corrupt transport and a real U+FFFD in user text.
        invalid_utf8 = True
        stdout_text = stdout_chunks.decode()
        out_file_text = output_file.read_text(encoding="utf-8", errors="replace") if output_file.exists() else None
    stderr_text = stderr_chunks.decode()
    exit_code = proc.returncode if proc.returncode is not None else -1

    parsed = parse_cli_output_and_usage(
        stdout_text, stderr_text, out_file_text, truncated=review_startup and stdout_chunks.truncated,
        provider_type=provider.type, command=cmd, provider_name=provider.name, review=review_startup,
    )
    status: CLIStatus = "ok" if exit_code == 0 else "error"
    retry_after_sec = None
    quota_kind = ""
    reset_at: float | None = None
    quota_summary = ""
    reliable_reset = False
    plain = ""
    quota_text = ""
    if timed_out:
        status = "timeout"
    elif stalled:
        status = "stalled"
    elif exit_code != 0 or (review_startup and parsed.error):
        if review_startup:
            # Do not rescan tool logs, review text or model-authored usage fields.
            plain, quota_text = _plain_diagnostics(stdout_text) if not parsed.structured else ("", "")
            haystack = "\n".join(filter(None, (stderr_text, parsed.error, plain)))
        else:
            haystack = _rate_limit_haystack(stdout_text, stderr_text)
        billing_signal = quota_parser.has_billing_exhaustion_signal(haystack)
        rate_matched = bool(provider.rate_limit_regex and re.search(provider.rate_limit_regex, haystack, re.IGNORECASE))
        if review_startup and any(key in haystack for key in (
            "usage_limit_exceeded", "retry_after_timestamp", "rate_limit_info", "RetryInfo", "RESOURCE_EXHAUSTED"
        )):
            rate_matched = True
        if billing_signal or rate_matched:
            status = "rate_limited"
            quota_info = quota_parser.parse_quota_signal(
                provider.name,
                provider_type=provider.type,
                base_url=provider.base_url,
                stdout=("\n".join(filter(None, (stderr_text, parsed.error, quota_text)))
                        if review_startup else stdout_text),
                stderr="" if review_startup else stderr_text,
            )
            quota_kind = ("billing_exhausted" if review_startup and billing_signal
                          else quota_info.quota_kind or "window_cooldown")
            reset_at = quota_info.reset_at
            quota_summary = quota_info.summary.encode("utf-8", "backslashreplace").decode("utf-8")
            reliable_reset = quota_info.reliable_reset
            retry_after_sec = (
                quota_info.retry_after_sec
                if quota_info.retry_after_sec is not None
                else parse_retry_after_seconds(haystack)
            )

    if status == "ok" and parsed.error:
        status = "error"
        if parsed.error not in stderr_text:
            stderr_text = f"{stderr_text}\n{parsed.error}" if stderr_text else parsed.error
    if status == "error" and provider.auth_error_regex and (exit_code != 0 or review_startup):
        auth_text = "\n".join(filter(None, (stderr_text[-4096:], parsed.error, plain[-4096:] if review_startup else "")))
        if re.search(provider.auth_error_regex, auth_text, re.IGNORECASE):
            status = "auth_failed"
    cost_usd = None
    if parsed.prompt_tokens + parsed.completion_tokens > 0:
        try:
            cost_usd = pricing.compute_token_cost_usd(
                model, parsed.prompt_tokens, parsed.completion_tokens, parsed.cached_tokens,
                pricing_table=provider.model_pricing,
                custom_pricing=pricing_settings.custom if pricing_settings else None,
                cache_path=pricing_settings.cache_path if pricing_settings else None,
                custom_path=pricing_settings.custom_path if pricing_settings else None,
            )
        except ValueError:
            # Malformed usage may report more cached tokens than prompt tokens.
            pass

    return CLIResult(
        status=status,
        exit_code=exit_code,
        stdout=stdout_text,
        stderr=stderr_text,
        duration_sec=duration,
        command=cmd,
        retry_after_sec=retry_after_sec,
        output_file_text=out_file_text,
        prompt_tokens=parsed.prompt_tokens,
        completion_tokens=parsed.completion_tokens,
        cached_tokens=parsed.cached_tokens,
        cost_usd=cost_usd,
        parsed_text=parsed.text if parsed.structured else None,
        invalid_utf8=invalid_utf8,
        output_truncated=review_startup and stdout_chunks.truncated,
        quota_kind=quota_kind,
        reset_at=reset_at,
        quota_summary=quota_summary,
        reliable_reset=reliable_reset,
    )


async def invoke_provider(
    provider: ProviderConfig,
    *,
    prompt: str,
    model: str,
    effort: str | None,
    output_file: Path | None,
    cwd: Path,
    credentials_path: Path | None = None,
    cli_executor: Callable[..., Awaitable[CLIResult]] | None = None,
    pricing_settings: PricingSettings | None = None,
    live_file: Path | None = None,
    on_stdout_chunk: Callable[[bytes], None] | None = None,
    **kwargs,
) -> CLIResult:
    """Dispatch HTTP with explicit effort or CLI with the original model spec.

    CLI calls require an output path and pass ``prompt_file`` in ``kwargs``.
    ``cli_executor`` preserves caller-supplied CLI execution hooks.
    ``pricing_settings`` supplies CLI rate overrides and pricing file paths.
    HTTP uses the explicit timeout, provider timeout, or caller default in that order.
    ``live_file`` is passed to the CLI executor only; HTTP calls have no live output.
    """
    if provider.type == "http":
        from . import http_provider

        hard_timeout_sec = kwargs.get("hard_timeout_sec")
        if hard_timeout_sec is None:
            hard_timeout_sec = provider.hard_timeout_sec or kwargs.get("default_hard_timeout")
        http_kwargs: dict[str, object] = {
            "prompt": prompt,
            "model": model,
            "effort": effort,
            "output_file": output_file,
            "cwd": cwd,
            "credentials_path": credentials_path,
            "hard_timeout_sec": hard_timeout_sec,
        }
        # Legacy transports/mocks receive the original arguments when pricing overrides are absent.
        if pricing_settings and (pricing_settings.custom or pricing_settings.cache_path or pricing_settings.custom_path):
            http_kwargs["pricing_settings"] = pricing_settings
        if kwargs.get("review_startup"):
            http_kwargs["review"] = True
        return await http_provider.run_http_provider(provider, **http_kwargs)

    if output_file is None:
        raise ValueError("CLI providers require an output file.")
    execute_cli = run_provider_cli if cli_executor is None else cli_executor
    if execute_cli is not run_provider_cli:
        kwargs.pop("recover_startup_errors", None)
        kwargs.pop("review_startup", None)
    from .credentials import (  # credentials imports this module
        DSH_CREDENTIAL_PROVIDERS, optional_env_for_provider, read_dsh_credential_refs, resolve_env_for_provider,
    )

    # Required keys only when nothing else supplies them: not in the environment, not set in the provider's
    # configured env (extra_env would override it), and not registered in DSH's own credential store for a
    # provider that reads it. An unreadable store means no key.
    try:
        required_env = resolve_env_for_provider(provider.name, credentials_path)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: no home directory can be determined
        required_env = {}
    required_env = {key: value for key, value in required_env.items() if not provider.env.get(key)}
    if required_env and provider.name in DSH_CREDENTIAL_PROVIDERS:
        refs = read_dsh_credential_refs()
        required_env = {key: value for key, value in required_env.items() if key not in refs}
    optional_env = optional_env_for_provider(provider.name, credentials_path)
    injected_env = {**required_env, **optional_env}
    # Only executors that take extra_env (the real one, or callers already passing it) receive the key.
    if injected_env and ("extra_env" in kwargs or execute_cli is run_provider_cli):
        kwargs["extra_env"] = {**injected_env, **(kwargs.get("extra_env") or {})}
    # Legacy executors receive their original keyword arguments with default pricing.
    if pricing_settings and (pricing_settings.custom or pricing_settings.cache_path or pricing_settings.custom_path):
        kwargs["pricing_settings"] = pricing_settings
    # Executors written before live output existed are called exactly as before when none is asked for.
    if live_file is not None:
        kwargs["live_file"] = live_file
    if on_stdout_chunk is not None:
        if execute_cli is run_provider_cli:
            kwargs["on_stdout_chunk"] = on_stdout_chunk
        else:
            try:
                params = inspect.signature(execute_cli).parameters
            except (TypeError, ValueError):
                params = {}
            if "on_stdout_chunk" in params or any(
                param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
            ):
                kwargs["on_stdout_chunk"] = on_stdout_chunk
    return await execute_cli(
        provider,
        prompt=prompt,
        model=model,
        output_file=output_file,
        workdir=cwd,
        **kwargs,
    )
