"""Strip ``vibebaton-action`` fences from a streamed assistant answer.

The model may propose actions in a fenced block whose info string is
``vibebaton-action``. Deltas are buffered per line so the opening line is
classified before anything leaves the backend; the block body and its closing
line are withheld, then parsed once the fence ends.

Lines end at LF, CRLF, or a lone CR. A trailing CR is kept back until the next
chunk (or ``flush``) shows whether it is a CRLF pair, so plain text still passes
through with its original line terminators.
"""

from __future__ import annotations

import json
import re
from typing import TypedDict

ACTION_FENCE_INFO = "vibebaton-action"

_NOTICE = {
    "zh": "有一条动作提议格式不对，已忽略",
    "en": "One action proposal was malformed and ignored",
}
_UNAVAILABLE_NOTICE = {
    "zh": "有一项操作现在不能执行，没有生成确认卡",
    "en": "One proposed action is not available now, so no confirmation card was created",
}

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)$")
_CLOSING_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


class ActionBlock(TypedDict, total=False):
    action: str
    params: dict[str, object]
    boundary: str
    open_view: str
    navigate_now: bool
    questions: list[object]


def light_notice(language: str) -> str:
    """Return the fixed one-line notice for a dropped proposal."""
    return _NOTICE["zh" if language == "zh" else "en"]


def unavailable_notice(language: str) -> str:
    """Return the fixed one-line notice for a well-formed proposal that Studio refused."""
    return _UNAVAILABLE_NOTICE["zh" if language == "zh" else "en"]


def _proposal(payload: object) -> ActionBlock | None:
    """Return the normalized proposal when ``payload`` has one of the three shapes."""
    if not isinstance(payload, dict):
        return None

    families = (
        "action" in payload or "params" in payload,
        "boundary" in payload,
        "open_view" in payload,
        any(key in payload for key in ("questions", "ask_user", "question")),
    )
    if sum(families) != 1:
        return None

    if families[0]:
        action = payload.get("action")
        params = payload.get("params")
        if isinstance(action, str) and isinstance(params, dict):
            return {"action": action, "params": params}
        return None
    if families[1]:
        boundary = payload["boundary"]
        return {"boundary": boundary} if isinstance(boundary, str) else None
    if families[3]:
        # Exactly one protocol key; besides the descriptive "summary", extra top-level
        # fields (multi_select, hidden, workspace_*) would bypass propose_question().
        keys = [key for key in ("questions", "ask_user", "question") if key in payload]
        if len(keys) != 1 or set(payload) - {keys[0], "summary"}:
            return None
        raw = payload[keys[0]]
        if isinstance(raw, dict):
            if set(raw) != {"questions"}:
                return None
            raw = raw["questions"]
        return {"questions": raw} if isinstance(raw, list) else None
    view = payload["open_view"]
    if not isinstance(view, str):
        return None
    # Descriptive keys are ignored like elsewhere; only an explicit `"navigate_now": true` is kept.
    return {"open_view": view, "navigate_now": True} if payload.get("navigate_now") is True else {"open_view": view}


def _reject_constant(value: str) -> object:
    """Reject the NaN and Infinity spellings that ``json.loads`` accepts."""
    raise ValueError(f"invalid JSON constant: {value}")


def _split_line(buffer: str) -> tuple[str, str] | None:
    """Split the first complete line off ``buffer``, or return None if incomplete.

    A CR at the very end is incomplete because the next chunk may start with LF.
    """
    newline = buffer.find("\n")
    carriage = buffer.find("\r")
    if carriage < 0:
        if newline < 0:
            return None
        return buffer[: newline + 1], buffer[newline + 1 :]
    if 0 <= newline < carriage:
        return buffer[: newline + 1], buffer[newline + 1 :]
    if carriage + 1 == len(buffer):
        return None
    if buffer[carriage + 1] == "\n":
        return buffer[: carriage + 2], buffer[carriage + 2 :]
    return buffer[: carriage + 1], buffer[carriage + 1 :]


def _closes_fence(body: str, char: str, marker: int) -> bool:
    """Return True when ``body`` is a closing fence for ``char`` at least ``marker`` long."""
    match = _CLOSING_RE.match(body)
    if match is None:
        return False
    fence = match.group(1)
    return fence[0] == char and len(fence) >= marker


class FenceStripper:
    """Remove action fences from a text stream while preserving other text."""

    def __init__(self) -> None:
        self._buffer = ""
        self._action_char = ""
        self._action_marker = 0
        self._plain_char = ""
        self._plain_marker = 0
        self._block_lines: list[str] = []
        self._blocks: list[ActionBlock] = []
        self._malformed = 0

    @property
    def malformed(self) -> int:
        """Number of action fences whose contents were not a valid proposal."""
        return self._malformed

    def blocks(self) -> list[ActionBlock]:
        """Return the proposals collected so far, in stream order."""
        return list(self._blocks)

    def feed(self, text: str) -> str:
        """Consume a chunk and return the complete lines safe to emit as a delta."""
        self._buffer += text
        safe: list[str] = []
        while True:
            split = _split_line(self._buffer)
            if split is None:
                break
            line, self._buffer = split
            emitted = self._consume(line)
            if emitted:
                safe.append(emitted)
        return "".join(safe)

    def flush(self) -> str:
        """Finalize the current stream and return buffered plain text.

        An unterminated action fence is malformed. A later ``feed`` starts a
        new stream rather than continuing this one.
        """
        pending = self._buffer
        self._buffer = ""

        if self._action_marker:
            if pending:
                self._consume(pending)
            if self._action_marker:
                self._malformed += 1
                self._end_action_fence()
            self._plain_marker = 0
            return ""

        if not pending:
            self._plain_marker = 0
            return ""
        emitted = self._consume(pending)
        if self._action_marker:
            self._malformed += 1
            self._end_action_fence()
            return ""
        self._plain_marker = 0
        return emitted

    def _consume(self, line: str) -> str:
        body = line[:-1] if line.endswith("\n") else line
        if body.endswith("\r"):
            body = body[:-1]

        if self._action_marker:
            if _closes_fence(body, self._action_char, self._action_marker):
                self._finish_block()
                self._end_action_fence()
                return ""
            self._block_lines.append(body)
            return ""

        if self._plain_marker:
            if _closes_fence(body, self._plain_char, self._plain_marker):
                self._plain_marker = 0
            return line

        match = _FENCE_RE.match(body)
        if match:
            fence = match.group(1)
            info = match.group(2).strip()
            # A backtick info string cannot contain backticks, so ```example```
            # is inline code rather than a fence opener.
            if fence[0] == "`" and "`" in info:
                return line
            if info == ACTION_FENCE_INFO:
                self._action_char = fence[0]
                self._action_marker = len(fence)
                self._block_lines = []
                return ""
            self._plain_char = fence[0]
            self._plain_marker = len(fence)
        return line

    def _finish_block(self) -> None:
        text = "\n".join(self._block_lines)
        self._block_lines = []
        try:
            payload = json.loads(text, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            self._malformed += 1
            return
        block = _proposal(payload)
        if block is None:
            self._malformed += 1
        else:
            self._blocks.append(block)

    def _end_action_fence(self) -> None:
        self._action_char = ""
        self._action_marker = 0
        self._block_lines = []
