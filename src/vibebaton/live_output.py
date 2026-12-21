"""Readable text from the live output file of a running model call.

The runner tees a provider CLI's stdout into ``<run_dir>/live/<artifact_key>.log`` unchanged.
Reading turns each JSON event line of Codex, Claude, Gemini, DSH, OpenCode or AGY into what the model said and which
tool it called. The functions here only read the named file and keep no state.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from .gate_log_io import open_gate_log

MAX_LIVE_OUTPUT_BYTES = 16 * 1024 * 1024
READ_WINDOW_BYTES = 262_144
MAX_LINE_CHARS = 2_000
LONG_LINE_NOTICE = "[line longer than 256 KiB skipped]\n"

_SCAN_BLOCK_BYTES = 65_536
_AGY_EVENTS = frozenset(("init", "step_update", "result"))
_CODEX_TYPES = frozenset((
    "thread.started", "turn.started", "turn.completed", "turn.failed",
    "item.started", "item.updated", "item.completed", "error",
))
_CLAUDE_TYPES = frozenset(("system", "assistant", "user", "result", "rate_limit_event"))
_GENERIC_TEXT_KEYS = ("text", "message", "content", "delta")
_CODEX_CONFIG_WARNING_RE = re.compile(
    r"^\s*Codex is ignoring \d+ unrecognized configuration settings?\b",
    re.IGNORECASE,
)


def _is_benign_codex_warning(message: object) -> bool:
    return isinstance(message, str) and bool(_CODEX_CONFIG_WARNING_RE.match(message))


def _line(prefix: str, value: object, limit: int | None = None) -> str:
    """One display line, or nothing when the event lacks the string it should show."""
    return f"{prefix}{value[:limit]}\n" if isinstance(value, str) else ""


_CALL_LINE_LIMIT = 480
_WRITE_TOOLS = frozenset(("write", "write_file", "write_to_file"))
_EDIT_TOOLS = frozenset(("edit", "edit_file", "multiedit", "multi_edit", "replace_file_content", "multi_replace_file_content"))


def _line_count(text: str) -> int:
    return len(text.splitlines()) if text else 0


def _summarize_file_tool(name: str, payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    lowered = name.lower()
    if lowered not in _WRITE_TOOLS and lowered not in _EDIT_TOOLS:
        return None
    path = next(
        (payload[k] for k in ("file_path", "path", "Path", "TargetFile") if isinstance(payload.get(k), str) and payload[k].strip()),
        None,
    )
    if path is None:
        return None
    if lowered in _WRITE_TOOLS:
        content = next(
            (payload[k] for k in ("content", "Content", "CodeContent") if isinstance(payload.get(k), str)),
            None,
        )
        if content is not None:
            return f"> {name} {path[:_CALL_LINE_LIMIT]} ({_line_count(content)} lines)\n"
        return f"> {name} {path[:_CALL_LINE_LIMIT]}\n"
    edits = next((payload[k] for k in ("edits", "Edits", "ReplacementChunks") if isinstance(payload.get(k), list)), None)
    if edits is not None:
        return f"> {name} {path[:_CALL_LINE_LIMIT]} ({len(edits)} edits)\n"
    old_text = next((payload[k] for k in ("old_string", "Target", "TargetContent") if isinstance(payload.get(k), str)), None)
    new_text = next((payload[k] for k in ("new_string", "Replacement", "ReplacementContent") if isinstance(payload.get(k), str)), None)
    if old_text is not None or new_text is not None:
        return f"> {name} {path[:_CALL_LINE_LIMIT]} (-{_line_count(old_text or '')}/+{_line_count(new_text or '')} lines)\n"
    return f"> {name} {path[:_CALL_LINE_LIMIT]}\n"


def _call_line(name: object, holder: object, key: str) -> str:
    """``> <tool> <summary or compact JSON>`` for a tool call whose arguments are ``holder[key]``."""
    if not isinstance(name, str) or not isinstance(holder, dict) or key not in holder:
        return ""
    summary = _summarize_file_tool(name, holder[key])
    if summary is not None:
        return summary
    try:
        arguments = json.dumps(holder[key], ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return ""
    return f"> {name} {arguments[:_CALL_LINE_LIMIT]}\n"


def _render_agy(event: dict[str, Any]) -> str:
    # AGY nests each event's fields in an object named after the event.
    body = event.get(event["event"])
    if not isinstance(body, dict):
        return ""
    if event["event"] == "result":
        status = body.get("status")
        return "[done]\n" if status == "SUCCESS" else _line("[error] ", status, 500)
    if event["event"] != "step_update":
        return ""
    step_type, state = body.get("step_type"), body.get("state")
    if step_type == "agent_response":
        delta = body.get("text_delta")
        if not isinstance(delta, str):
            return ""
        # Deltas are pieces of one reply; only the last one ends the line.
        return delta if state != "DONE" or delta.endswith("\n") else delta + "\n"
    if step_type == "tool" and state == "ACTIVE":
        return _call_line(body.get("tool_name"), body.get("tool_info"), "parameters")
    return ""


def _render_codex(event: dict[str, Any]) -> str:
    kind = event["type"]
    if kind == "error":
        msg = event.get("message")
        if _is_benign_codex_warning(msg):
            return ""
        return _line("[error] ", msg, 500)
    if kind == "turn.failed":
        return "[failed]\n"
    item = event.get("item")
    if not isinstance(item, dict):
        return ""
    item_type = item.get("type")
    if kind == "item.started":
        return _line("> ", item.get("command"), 300) if item_type == "command_execution" else ""
    if kind != "item.completed":
        return ""
    if item_type == "agent_message":
        return _line("", item.get("text"))
    if item_type == "reasoning":
        return _line("· ", item.get("text"), 300)
    if item_type == "command_execution":
        code = item.get("exit_code")
        return f"  exit {code}\n" if type(code) is int and code != 0 else ""
    if item_type == "file_change":
        changes = item.get("changes")
        paths = [change["path"] for change in changes
                 if isinstance(change, dict) and isinstance(change.get("path"), str)] if isinstance(changes, list) else []
        return _line("> edit ", ", ".join(paths), 300) if paths else ""
    if item_type == "mcp_tool_call":
        server, tool = item.get("server"), item.get("tool")
        return f"> {server}.{tool}\n" if isinstance(server, str) and isinstance(tool, str) else ""
    if item_type == "web_search":
        return _line("> search ", item.get("query"), 300)
    if item_type == "error":
        return _line("[error] ", item.get("message"), 500)
    return ""


def _render_claude(event: dict[str, Any]) -> str:
    kind = event["type"]
    if kind == "assistant":
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        parts: list[str] = []
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(_line("", block.get("text")))
            elif block.get("type") == "tool_use":
                parts.append(_call_line(block.get("name"), block, "input"))
        return "".join(parts)
    if kind == "system":
        detail = event.get("detail")
        return _line("· ", detail) if event.get("subtype") == "task_summary" and detail else ""
    if kind == "result":
        return _line("[error] ", event.get("result"), 500) if event.get("is_error") else "[done]\n"
    return ""


def _render_opencode(kind: object, event: dict[str, Any]) -> str | None:
    """Render OpenCode events wrapped in ``part``, background waits, and structured errors."""
    part = event.get("part")
    if kind == "text" and isinstance(part, dict) and isinstance(part.get("text"), str):
        return _line("", part["text"])
    if kind == "reasoning" and isinstance(part, dict) and isinstance(part.get("text"), str):
        return _line("· ", part["text"]) if part["text"] else ""
    if kind == "tool_use" and isinstance(part, dict):
        tool, state = part.get("tool"), part.get("state")
        status = state.get("status") if isinstance(state, dict) else None
        if isinstance(tool, str) and tool and status in ("pending", "running", "completed", "error"):
            header = f"> {tool[:100]} [{status}]"
            if "input" in state and state["input"] is not None:
                try:
                    arguments = json.dumps(state["input"], ensure_ascii=False, separators=(",", ":"))
                except (TypeError, ValueError):
                    pass
                else:
                    header += f" {arguments[:MAX_LINE_CHARS]}"
            parts = [header + "\n"]
            output = state.get("output")
            if isinstance(output, str) and output:
                out = output[:MAX_LINE_CHARS]
                parts.append(out if out.endswith("\n") else out + "\n")
            tool_error = state.get("error")
            if isinstance(tool_error, str) and tool_error:
                parts.append(_line("[error] ", tool_error, MAX_LINE_CHARS))
            return "".join(parts)
        return ""
    if kind == "background_wait":
        jobs = event.get("jobs")
        if isinstance(jobs, list) and jobs:
            titles = [
                job["title"].strip()
                for job in jobs
                if isinstance(job, dict) and isinstance(job.get("title"), str) and job["title"].strip()
            ]
            if titles:
                return f"[waiting] background jobs ({len(jobs)}): {', '.join(titles)[:MAX_LINE_CHARS]}\n"
            return f"[waiting] background jobs: {len(jobs)}\n"
        return ""
    if kind == "error" and not event.get("message") and isinstance(event.get("error"), dict):
        err = event["error"]
        err_name = err.get("name")
        data = err.get("data")
        err_msg = err.get("message")
        data_msg = data.get("message") if isinstance(data, dict) else None
        detail = err_msg if isinstance(err_msg, str) and err_msg else (
            data_msg if isinstance(data_msg, str) and data_msg else None
        )
        if isinstance(err_name, str) and err_name:
            if detail:
                return _line(f"[error] {err_name[:120]}: ", detail, MAX_LINE_CHARS)
            return _line("[error] ", err_name, 120)
        if detail:
            return _line("[error] ", detail, MAX_LINE_CHARS)
        return ""
    return None


def render_line(line: str) -> str:
    """Display text for one raw output line: a model's words, a tool call, or nothing.

    A returned line ends with a newline. AGY and Gemini reply deltas are exceptions, so the pieces of
    a sentence join up. Missing or mistyped fields give an empty string, never an exception.
    """
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return line[:MAX_LINE_CHARS] + "\n"
    if not isinstance(event, dict):
        return ""
    # Each tool is recognised only by the listed values; anything else falls through to the generic rule.
    name, kind = event.get("event"), event.get("type")
    if isinstance(name, str) and name in _AGY_EVENTS:
        return _render_agy(event)
    # Gemini emits text fragments. DSH can wrap the assistant content in a message.
    if kind in ("message", "assistant_message") or kind is None and "role" in event:
        inner = event.get("message")
        message = inner if isinstance(inner, dict) else event
        if any(obj.get("role", "assistant") != "assistant" for obj in (event, message)):
            return ""
        content = message.get("content")
        if isinstance(content, str):
            return content if event.get("delta") is True else _line("", content, MAX_LINE_CHARS)
        if isinstance(content, list):
            return _render_claude({"type": "assistant", "message": message})
    # OpenCode wraps text, reasoning, and tool activity in part. Render them directly before
    # falling through to the generic guards below (which drop non-OpenCode reasoning/tool output).
    opencode_rendered = _render_opencode(kind, event)
    if opencode_rendered is not None:
        return opencode_rendered
    if kind == "error" and event.get("severity") == "warning":
        return _line("[warning] ", event.get("message"), 500)
    if kind in ("thinking", "reasoning", "tool_result", "tool_output"):
        return ""
    if kind == "tool_use" and "tool_name" in event:
        return _line("> ", event.get("tool_name"), 100)
    if kind == "tool_call" and "arguments" in event:
        return _line("> ", event.get("name"), 100)
    if kind == "result" and "status" in event and event["status"] != "success":
        return _line("[error] ", event["status"], 100)
    if isinstance(kind, str) and kind in _CODEX_TYPES:
        return _render_codex(event)
    if isinstance(kind, str) and kind in _CLAUDE_TYPES:
        return _render_claude(event)
    for key in _GENERIC_TEXT_KEYS:
        if isinstance(event.get(key), str):
            return event[key][:MAX_LINE_CHARS] + "\n"
    return ""


def read_chunk(
    path: Path, offset: int, *, finished: bool, raw: bool, limit: int = READ_WINDOW_BYTES,
) -> dict[str, Any]:
    """Read complete lines from byte ``offset`` and return their display text and the next offset.

    A trailing partial line waits for the next read unless the call has ``finished``. ``reset`` says
    the offset was past the end and reading restarted at 0. ``available`` is false when the file
    cannot be opened as a single-link regular file.
    """
    try:
        with open_gate_log(path, "rb") as stream:
            # Work on the size seen now; bytes appended meanwhile belong to the next read.
            size = os.fstat(stream.fileno()).st_size
            reset = offset > size
            start = 0 if reset else max(offset, 0)
            stream.seek(start)
            window = stream.read(min(limit, size - start))
            end = start + len(window)
            cut = window.rfind(b"\n") + 1
            skipped = False
            if cut == 0 and end < size:
                # The line is longer than the window: skip it instead of holding it in memory.
                while end < size and cut == 0:
                    block = stream.read(min(_SCAN_BLOCK_BYTES, size - end))
                    if not block:
                        break
                    found = block.find(b"\n")
                    cut = end + found + 1 - start if found >= 0 else 0
                    end += len(block)
                skipped = cut > 0 or finished
                window = b""
    except (OSError, ValueError):
        return {"available": False, "offset": offset, "text": "", "eof": True, "reset": False, "capped": False}

    if skipped:
        text = LONG_LINE_NOTICE
        next_offset = start + cut if cut else size
    else:
        if finished and end == size:
            cut = len(window)
        lines = window[:cut].split(b"\n")
        if lines[-1] == b"":
            lines.pop()
        decoded = (line.decode("utf-8", errors="replace").rstrip("\r") for line in lines)
        text = "".join(line[:MAX_LINE_CHARS] + "\n" if raw else render_line(line) for line in decoded)
        next_offset = start + cut
    return {
        "available": True, "offset": next_offset, "text": text, "eof": next_offset == size,
        "reset": reset, "capped": size >= MAX_LIVE_OUTPUT_BYTES,
    }
