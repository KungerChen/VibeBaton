"""Build in-memory exports of assistant memory and chat logs."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Literal

from . import case_export

if TYPE_CHECKING:
    from .assistant_memory import LogRecord, LogSession, MemoryItem, MemoryStore
    from .case_export import _RedactionContext


_Redactor = Callable[[str], str]
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")


def _close_unclosed_fences(text: str) -> str:
    """Append a matching closing fence if an exported entry leaves a code fence open."""
    active: tuple[str, int] | None = None
    for line in text.replace("\r\n", "\n").split("\n"):
        match = _FENCE_RE.match(line)
        if not match:
            continue
        marker, rest = match.groups()
        if active is None:
            if marker[0] == "`" and "`" in rest:
                continue
            active = (marker[0], len(marker))
        elif marker[0] == active[0] and len(marker) >= active[1] and not rest.strip():
            active = None
    if active is None:
        return text
    closing = active[0] * active[1]
    return f"{text}\n{closing}" if text and not text.endswith("\n") else f"{text}{closing}"


def _redactor(redacted: bool, context: _RedactionContext | None) -> _Redactor:
    if not redacted:
        return lambda text: text
    if context is None:
        raise ValueError("A redacted export requires a redaction context")
    return lambda text: case_export.sanitize_text(text, context)


def _sanitize_json(value: Any, sanitize: _Redactor) -> Any:
    """Sanitize every string value in a JSON document, leaving its keys and other values alone."""
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, list):
        return [_sanitize_json(item, sanitize) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_json(item, sanitize) for key, item in value.items()}
    return value


def _markdown_memories(items: Sequence[MemoryItem], sanitize: _Redactor) -> list[str]:
    lines = ["## Project memory", ""]
    if not items:
        return [*lines, "_No memory items._", ""]
    for item in items:
        lines.extend((f"### Memory {sanitize(item['id'])}", ""))
        lines.extend((
            f"- Created: {sanitize(item['created_at'])}",
            f"- Updated: {sanitize(item['updated_at'])}",
        ))
        if item["tags"]:
            lines.append("- Tags: " + ", ".join(sanitize(tag) for tag in item["tags"]))
        if item["source_session_id"]:
            lines.append(f"- Source session: {sanitize(item['source_session_id'])}")
        lines.extend(("", _close_unclosed_fences(sanitize(item["content"])), ""))
    return lines


def _markdown_sessions(
    sessions: Sequence[tuple[LogSession, Sequence[LogRecord]]], sanitize: _Redactor,
) -> list[str]:
    lines = ["## Chat logs", ""]
    if not sessions:
        return [*lines, "_No chat sessions._", ""]
    for summary, records in sessions:
        lines.extend((
            f"### Session {sanitize(summary['session_id'])}", "",
            f"- Started: {sanitize(summary['started_at'])}",
            f"- Updated: {sanitize(summary['updated_at'])}",
            f"- Messages: {summary['message_count']}",
        ))
        if summary.get("run_id"):
            lines.append(f"- Run: {sanitize(summary['run_id'])}")
        lines.append("")
        for record in records:
            lines.extend((
                f"#### Message {sanitize(record['id'])}", "",
                f"- At: {sanitize(record['at'])}",
                f"- Role: {sanitize(record['role'])}",
            ))
            if "text" in record:
                lines.extend(("", _close_unclosed_fences(sanitize(record["text"]))))
            if "card" in record:
                # Sanitize values before serializing so multi-line diff and stack rules can still match.
                card = json.dumps(_sanitize_json(record["card"], sanitize), ensure_ascii=False, sort_keys=True)
                lines.extend(("", f"- Card: {card}"))
            if "code" in record:
                lines.append(f"- Code: {sanitize(record['code'])}")
            if "route" in record:
                lines.append(f"- Route: {sanitize(record['route'])}")
            lines.append("")
    return lines


def _markdown(
    items: Sequence[MemoryItem], sessions: Sequence[tuple[LogSession, Sequence[LogRecord]]],
    scope: Literal["all", "selected"], redacted: bool, exported_at: str, sanitize: _Redactor,
) -> str:
    lines = [
        "# Studio assistant export", "",
        f"- Exported: {exported_at}",
        f"- Scope: {scope}",
        f"- Redacted: {'yes' if redacted else 'no'}",
        "",
        *_markdown_memories(items, sanitize),
        *_markdown_sessions(sessions, sanitize),
    ]
    return "\n".join(lines)


def build_export(
    store: MemoryStore,
    scope: Literal["all", "selected"],
    memory_ids: Sequence[str] | None,
    session_ids: Sequence[str] | None,
    fmt: Literal["markdown", "json"],
    redacted: bool,
    redaction_context: _RedactionContext | None,
) -> tuple[str, str]:
    """Return the suggested filename and complete export text."""
    if scope == "selected":
        wanted_memories = set(memory_ids or ())
        wanted_sessions = set(session_ids or ())
        if wanted_memories:
            try:
                items = [item for item in store.list_items() if item["id"] in wanted_memories]
            except ValueError:
                items = []
        else:
            items = []
        summaries = (
            [summary for summary in store.list_sessions() if summary["session_id"] in wanted_sessions]
            if wanted_sessions else []
        )
    else:
        try:
            items = store.list_items()
        except ValueError:
            items = []
        summaries = store.list_sessions()
    sessions = [(summary, store.read_session(summary["session_id"])) for summary in summaries]
    sanitize = _redactor(redacted, redaction_context)

    now = time.gmtime()
    exported_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", now)
    extension = "md" if fmt == "markdown" else "json"
    filename = f"assistant-export-{time.strftime('%Y%m%d-%H%M%S', now)}.{extension}"

    if fmt == "json":
        document: dict[str, Any] = {
            "schema_version": 1,
            "exported_at": exported_at,
            "scope": scope,
            "redacted": redacted,
            "memories": items,
            "sessions": [
                {
                    "session_id": summary["session_id"],
                    "started_at": summary["started_at"],
                    "updated_at": summary["updated_at"],
                    "records": records,
                }
                for summary, records in sessions
            ],
        }
        if redacted:
            document = _sanitize_json(document, sanitize)
        return filename, json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n"

    return filename, _markdown(items, sessions, scope, redacted, exported_at, sanitize)
