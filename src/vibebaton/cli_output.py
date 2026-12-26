"""Parse provider CLI output: usage, response text, review transport and error excerpts (moved from cli_runner)."""
from __future__ import annotations

import json
import re
import signal
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import PureWindowsPath
from typing import cast, Literal

from . import pricing, quota_parser


@dataclass(frozen=True)
class ParsedCLIOutput:
    """A CLI response with usage normalized to cached tokens within the prompt."""

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    structured: bool = False
    error: str | None = None
    cost_usd: float | None = None


_CLIFormat = Literal["claude", "codex", "dsh", "gemini", "agy", "opencode"]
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
    if binary in ("opencode", "opencode-cli") or name == "opencode":
        return "opencode"
    arg_pairs = list(zip(command, command[1:]))
    if ("--format", "json") in arg_pairs or "--format=json" in command:
        if "opencode" in hints or "opencode-cli" in hints:
            return "opencode"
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
        if kind in ("step_start", "step_finish") and isinstance(event.get("part"), dict):
            return "opencode"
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
    # Claude's own amount also covers 1-hour cache writes and subagents. It guesses for models it does not know
    # (older versions leave out costBasis), and after a crash it writes zero whatever was spent.
    cost = pricing._nonnegative_float(result.get("total_cost_usd"))
    models = result.get("modelUsage")
    guessed = isinstance(models, dict) and any(
        (row.get("costBasis") or ("list" if "claude" in name else "unknown")) == "unknown"
        for name, row in models.items() if isinstance(row, dict)
    )
    if guessed or not cost and result.get("subtype") == "error_during_execution":
        cost = None
    return ParsedCLIOutput(text, prompt, completion, cached, structured=True, error=claude_error, cost_usd=cost)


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


def _is_gemini_stream(events: list[_JSONEvent]) -> bool:
    return any(e.get("type") == "init" or e.get("type") == "message" and "role" in e
               or (e.get("type") == "result" and "status" in e and "result" not in e and "response" not in e)
               for e in events)


def _gemini_stream_answer(events: list[_JSONEvent]) -> str:
    """Only a successful final event closes the assistant turn following the last tool."""
    pieces: list[str] = []
    for index, event in enumerate(events):
        kind = event.get("type")
        if kind == "result":
            if index != len(events) - 1 or event.get("status") != "success" or not _finished_answer(event):
                return ""
            return "".join(pieces)
        if kind == "message" and event.get("role") == "assistant":
            content = event.get("content")
            if not isinstance(content, str) or not _finished_answer(event):
                return ""
            if event.get("delta") is not True:
                pieces.clear()
            pieces.append(content)
        elif kind in ("tool_use", "tool_result") or kind == "message" and event.get("role") == "user":
            pieces.clear()
        elif not (kind == "init" and index == 0 or kind == "error" and event.get("severity") == "warning"):
            return ""
    return ""


def _parse_gemini_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    prompt = completion = cached = 0
    for event in events:
        stats = event.get("stats")
        if isinstance(stats, dict) and event.get("type") == "result" and "input_tokens" in stats:
            prompt += _token_count(stats, "input_tokens")
            completion += _token_count(stats, "output_tokens")
            cached += _token_count(stats, "cached")
            continue  # Stream totals already include the per-model breakdown.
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
    if _is_gemini_stream(events):
        stream = _gemini_stream_answer(events)
        return ParsedCLIOutput(stream, prompt, completion, cached, structured=True,
                               error=None if stream.strip() else "Gemini stream has no complete answer")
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
    # agy leaves cache reads out of input_tokens.
    return ParsedCLIOutput(out_text, prompt + cached, completion, cached, structured=True, error=error)


def _parse_opencode_output(events: list[_JSONEvent], file_text: str | None, stdout: str) -> ParsedCLIOutput:
    prompt = completion = cached = 0
    text_parts: list[str] = []
    errors: list[str] = []
    for event in events:
        etype = event.get("type")
        part = event.get("part")
        part_dict = part if isinstance(part, dict) else {}
        if etype == "text":
            txt = part_dict.get("text")
            if isinstance(txt, str) and txt:
                text_parts.append(txt)
        elif etype == "step_finish":
            tokens = part_dict.get("tokens")
            if isinstance(tokens, dict):
                prompt += _token_count(tokens, "input", "input_tokens", "prompt_tokens")
                completion += _token_count(tokens, "output", "output_tokens", "completion_tokens")
                completion += _token_count(tokens, "reasoning", "reasoning_tokens")
                cache = tokens.get("cache")
                if isinstance(cache, dict):
                    read = _token_count(cache, "read", "cache_read", "cached_tokens")
                    cached += read
                    prompt += read + _token_count(cache, "write")  # "input" is only the uncached part.
        elif etype == "error":
            errors.extend(_extract_error_strings(event.get("error") or part_dict.get("error") or event))

    text = "".join(text_parts)
    error_msg = "; ".join(dict.fromkeys(errors)) if errors and not text.strip() else None
    return ParsedCLIOutput(text or file_text or stdout, prompt, completion, cached, structured=True, error=error_msg)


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


def _claude_task_notice(record: _JSONEvent) -> bool:
    """Claude uses summary for background task status, independent of the review answer."""
    return record.get("type") == "system" and record.get("subtype") in ("task_summary", "task_notification")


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
                     or (e.get("type") in ("turn.failed", "error", "rate_limit_event")
                         or driver == "claude" and _claude_task_notice(e))
                     and (verdict_fields - {"summary"}).isdisjoint(e)) and (
            e.get("type") in _KNOWN_STREAM_BENIGN_TYPES or e.get("event") in _KNOWN_AGY_EVENTS
            or e.get("role") == "assistant" or "response" in e or "result" in e
            or (dsh_input and any(k in e for k in ("content", "message", "text")))
            or e.get("type") in ("progress", "stream_event") or _dsh_message_role(e) == "assistant"
            or "error" in e or "errors" in e or "token_usage" in e or "metrics" in e
            or (e.keys() == {"usage"} and (len(events) > 1 or truncated))
            or (dsh_input and e.get("type") in _DSH_USAGE_KEYS and "usage" in e)
            or (driver == "gemini" and (isinstance(e.get("stats"), dict) or e.get("type") in ("init", "tool_use")))
        )]
        bare = len(envelopes) != len(events)
        if not envelopes:
            return ParsedCLIOutput(stdout, structured=True)
        events = envelopes

    file_text = output_file_text if output_file_text and output_file_text.strip() else None
    output_format = _detect_cli_format(events, provider_type, command, provider_name)
    parsers = {"claude": _parse_claude_output, "codex": _parse_codex_output, "dsh": _parse_dsh_output,
               "gemini": _parse_gemini_output, "agy": _parse_agy_output,
               "opencode": _parse_opencode_output}
    completed_events = events
    if review and output_format == "codex":
        completed_events = [record for record in events if record.get("type") not in ("item.started", "item.updated")]
    parsed = (parsers[output_format](completed_events, file_text, stdout)
              if output_format else ParsedCLIOutput(stdout))
    if not review:
        return parsed

    # A result-shaped record alone isn't sufficient to identify the provider.
    retry_ok = (output_format == "claude" and not (bare or damaged or truncated)
                and _detect_cli_format([], provider_type, command, provider_name) == "claude")
    error = _review_transport_failure(events, output_format, allow_retry=retry_ok)
    if error:
        return replace(parsed, text="", structured=True, error=error)
    if bare or damaged or truncated:
        return replace(parsed, text=stdout, structured=True, error=None)

    # Usage covers the whole invocation. Choose the last answer *including*
    # an empty turn, which must never inherit an earlier message or output file.
    if output_format == "gemini" and _is_gemini_stream(events):
        return parsed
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
        if driver == "claude" and _claude_task_notice(record):
            if answer is None:
                answer = ""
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


def _recovered_claude_retry(record: _JSONEvent, events: list[_JSONEvent]) -> bool:
    """A retry notice is provisional only when the same CLI session ended successfully."""
    allowed = {"type", "subtype", "attempt", "max_retries", "retry_delay_ms", "error_status",
               "error", "session_id", "uuid"}
    if record.keys() != allowed or record["type"] != "system" or record["subtype"] != "api_retry":
        return False
    session = record["session_id"]
    last = events[-1]
    return (isinstance(session, str) and bool(session) and session == last.get("session_id")
            and type(record["attempt"]) is int and type(record["max_retries"]) is int
            and 0 < record["attempt"] <= record["max_retries"]
            and last.get("type") == "result" and last.get("subtype") == "success"
            and last.get("is_error") is False and not last.get("error") and not last.get("errors")
            and isinstance(last.get("result"), str) and bool(last["result"].strip())
            and not any(e.get("type") == "result" for e in events[:-1]))


def _review_transport_failure(events: list[_JSONEvent], driver: _CLIFormat | None, *, allow_retry: bool = False) -> str:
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
        if allow_retry and kind == "system" and _recovered_claude_retry(record, events):
            continue
        if driver == "gemini" and kind == "error" and record.get("severity") == "warning" and not record.get("error"):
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


def _metered_error_excerpt(event: _JSONEvent) -> str:
    """Keep service codes and reset times alongside the human-readable CLI diagnostic."""
    kind = event.get("type")
    if (kind in ("tool_call", "tool_result", "tool_use", "user")
            or event.get("event") in ("init", "step_update", "tool_result", "user")
            or _dsh_message_role(event) in ("tool", "user")):
        return ""
    excerpt = _event_error_excerpt(event)
    if kind == "rate_limit_event":
        return json.dumps({"type": kind, "rate_limit_info": event["rate_limit_info"]}) if excerpt else ""
    body = event.get("result") if event.get("event") == "result" else event
    if kind == "item.completed":
        body = event.get("item")
        if not isinstance(body, dict) or body.get("type") != "error":
            return ""
    elif kind == "error" and not event.get("error") and isinstance(event.get("part"), dict):
        body = event["part"]  # OpenCode can nest the service error in a part.
    if not isinstance(body, dict):
        return excerpt
    fields = ("error", "errors", "code", "spend_control_reached", "retry_after_timestamp",
              "rate_limits", "details", "resetsAt")
    if (not kind and not _dsh_message_role(body)
            and str(body.get("status", "")).casefold() not in _REVIEW_COMPLETE):
        fields += ("message", "detail", "reason")
    elif not (excerpt or body.get("error") or body.get("errors") or body.get("is_error")
              or body.get("type") in ("error", "turn.failed")):
        return ""
    elif kind == "result" and isinstance(body.get("message"), str):
        fields += ("message",)
    details = quota_parser.service_diagnostics({k: body[k] for k in fields if k in body})
    return "\n".join(dict.fromkeys(filter(None, (excerpt, *details))))


def _cli_failure_diagnostics(stdout_text: str, stderr_text: str, *, meter_cli: bool) -> tuple[str, str]:
    """Quota detection accepts plain text. Only explicit failure records can signal a login error on stdout."""
    pieces: list[str] = []
    errors: list[str] = []
    if stderr_text:
        pieces.append(stderr_text)
    if not stdout_text:
        return stderr_text, ""

    doc = _json_object(stdout_text)
    lines = [stdout_text] if doc is not None else stdout_text.splitlines()
    for index, line in enumerate(lines):
        event = doc if doc is not None else _json_object(line)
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
        err = _metered_error_excerpt(event) if meter_cli else _event_error_excerpt(event)
        if err:
            pieces.append(err)
            body = event.get("result") if event.get("event") == "result" else event
            if meter_cli and (event.get("type") or isinstance(body, dict) and (
                body.get("error") or body.get("errors") or body.get("is_error") is True
                or str(body.get("status", "")).casefold() in ("failed", "error", "401")
            )):
                errors.append(err)
        elif (
            not meter_cli and event.get("type") not in _KNOWN_STREAM_BENIGN_TYPES + ("init", "tool_use")
            and event.get("event") not in _KNOWN_AGY_EVENTS
            and not ("status" in event and (doc is not None or any(
                k in event for k in ("response", "error", "denied_actions"))))
        ):
            pieces.append(line)
    return "\n".join(pieces), "\n".join(errors)


def _rate_limit_haystack(stdout_text: str, stderr_text: str) -> str:
    return _cli_failure_diagnostics(stdout_text, stderr_text, meter_cli=False)[0]
