"""Read-only repository tools for the Studio assistant.

Every path goes through :func:`assistant_tools.resolve_repo_path`, so listing,
search and reads share the same repository boundary, excluded-path rules and
binary-file check. Standard OpenSSH private-key names are denied on top of that
shared rule, and search also skips a file containing a NUL byte past the shared
8 KiB sniff. Lines are counted with text-file iterator rules, so an in-line form
feed is content rather than a line break. Long results are paged; each page states
its total and the position of the next page. Importing this module registers
its tools in ``assistant_tools.REGISTRY``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path, PureWindowsPath

from .assistant_tools import (
    REGISTRY,
    RepoPathError,
    ToolContext,
    ToolDef,
    ToolResult,
    reject,
    resolve_repo_path,
)

_LIST_PAGE_SIZE = 200
_SEARCH_PAGE_SIZE = 100
_MAX_LINE_BYTES = 2000
_GIT_TIMEOUT_SEC = 10
_GIT = ("git", "--no-optional-locks")
# resolve_repo_path already rejects id_rsa; cover the other default OpenSSH names.
_SSH_KEY_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_xmss")


class _ArgumentError(ValueError):
    """A tool argument that does not match the tool's JSON schema."""


def _reject_unknown(arguments: Mapping[str, object], allowed: set[str]) -> str | None:
    unknown = sorted(set(arguments) - allowed)
    if not unknown:
        return None
    return f"Unknown argument(s): {', '.join(unknown)}."


def _path_argument(context: ToolContext, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise _ArgumentError("`path` must be a non-empty string.")
    if "\x00" in value:
        raise RepoPathError("Invalid repository path.")
    if any(_is_private_key_name(part) for part in PureWindowsPath(value).parts):
        raise RepoPathError("Path is excluded from repository reads.")
    path = resolve_repo_path(context.repo_root, value)
    if _is_private_key_path(path):
        raise RepoPathError("Path is excluded from repository reads.")
    return path


def _integer_argument(
    arguments: Mapping[str, object],
    name: str,
    default: int,
) -> int:
    value = arguments.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _ArgumentError(f"`{name}` must be a positive integer.")
    return value


def _display(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_private_key_name(name: str) -> bool:
    """Match the default OpenSSH private-key file names."""
    return name.rstrip(" .").casefold().startswith(_SSH_KEY_PREFIXES)


def _is_private_key_path(path: Path) -> bool:
    return _is_private_key_name(path.name)


def _visible_entries(root: Path, directory: Path) -> list[Path]:
    """Return the allowed children of a directory, sorted by name.

    ``resolve_repo_path`` provides the exclusion and binary-file rules; a child
    it refuses is skipped instead of failing the whole listing.
    """
    try:
        children = sorted(directory.iterdir(), key=lambda entry: entry.name.casefold())
    except OSError as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc

    visible: list[Path] = []
    for child in children:
        if _is_private_key_path(child):
            continue
        relative = child.relative_to(root).as_posix()
        try:
            resolved = resolve_repo_path(root, relative)
        except RepoPathError:
            continue
        if _is_private_key_path(resolved):
            continue
        visible.append(resolved)
    return visible


def _walk_text_files(root: Path, directory: Path, seen: set[Path]) -> Iterator[Path]:
    for entry in _visible_entries(root, directory):
        if entry.is_dir():
            if entry in seen:
                continue
            seen.add(entry)
            yield from _walk_text_files(root, entry, seen)
        else:
            yield entry


def _truncate_line(line: str) -> tuple[str, bool]:
    encoded = line.encode("utf-8", errors="replace")
    if len(encoded) <= _MAX_LINE_BYTES:
        return line, False
    prefix = encoded[:_MAX_LINE_BYTES].decode("utf-8", errors="ignore")
    marker = f" [... truncated after {_MAX_LINE_BYTES} bytes of {len(encoded)} ...]"
    return prefix + marker, True


def _text_lines(text: str) -> list[str]:
    """Split text exactly as a text-file iterator does.

    ``str.splitlines`` also breaks on form feeds and other control characters;
    universal-newline translation has already turned every real terminator into
    ``\\n``, so only ``\\n`` may count as a line boundary.
    """
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _list_repo_files(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    problem = _reject_unknown(arguments, {"path", "page"})
    if problem is not None:
        return reject("list_repo_files", problem)
    try:
        path = _path_argument(context, arguments.get("path", "."))
        page = _integer_argument(arguments, "page", 1)
    except _ArgumentError as exc:
        return reject("list_repo_files", str(exc))

    if not path.is_dir():
        return reject("list_repo_files", "Path is a file; use read_repo_file instead.")

    root = context.repo_root.resolve()
    entries = [
        _display(root, entry) + "/" if entry.is_dir() else _display(root, entry)
        for entry in _visible_entries(root, path)
    ]
    total = len(entries)
    start = (page - 1) * _LIST_PAGE_SIZE
    shown = entries[start:start + _LIST_PAGE_SIZE]
    next_page = page + 1 if start + _LIST_PAGE_SIZE < total else None
    return ToolResult(ok=True, data={
        "path": _display(root, path),
        "page": page,
        "page_size": _LIST_PAGE_SIZE,
        "total": total,
        "next_page": next_page,
        "entries": shown,
    })


def _search_repo_code(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    problem = _reject_unknown(arguments, {"query", "path", "page"})
    if problem is not None:
        return reject("search_repo_code", problem)
    query = arguments.get("query")
    if not isinstance(query, str) or not query:
        return reject("search_repo_code", "`query` must be a non-empty string.")
    try:
        path = _path_argument(context, arguments.get("path", "."))
        page = _integer_argument(arguments, "page", 1)
    except _ArgumentError as exc:
        return reject("search_repo_code", str(exc))

    root = context.repo_root.resolve()
    start = (page - 1) * _SEARCH_PAGE_SIZE
    stop = start + _SEARCH_PAGE_SIZE
    total = 0
    hits: list[dict[str, object]] = []
    if path.is_file():
        sources = [path]
    else:
        sources = list(_walk_text_files(root, path, {path}))
    for source in sources:
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # The shared sniff only covers the first 8 KiB; a later NUL still marks
        # a binary file and nothing from it may reach the caller.
        if "\x00" in text:
            if path.is_file():
                return ToolResult(ok=True, data={
                    "query": query,
                    "page": page,
                    "page_size": _SEARCH_PAGE_SIZE,
                    "total": 0,
                    "next_page": None,
                    "hits": [],
                    "message": "The selected file is binary; no content was searched.",
                })
            continue
        for number, line in enumerate(_text_lines(text), 1):
            if query not in line:
                continue
            if start <= total < stop:
                hits.append({
                    "path": _display(root, source),
                    "line": number,
                    "text": _truncate_line(line)[0],
                })
            total += 1

    return ToolResult(ok=True, data={
        "query": query,
        "path": _display(root, path),
        "page": page,
        "page_size": _SEARCH_PAGE_SIZE,
        "total": total,
        "next_page": page + 1 if stop < total else None,
        "hits": hits,
    })


def _read_repo_file(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    problem = _reject_unknown(arguments, {"path", "start_line", "line_count"})
    if problem is not None:
        return reject("read_repo_file", problem)
    if "path" not in arguments:
        return reject("read_repo_file", "`path` is required.")
    try:
        path = _path_argument(context, arguments.get("path"))
        start_line = _integer_argument(arguments, "start_line", 1)
        line_count = _integer_argument(arguments, "line_count", 400)
    except _ArgumentError as exc:
        return reject("read_repo_file", str(exc))

    if path.is_dir():
        return reject("read_repo_file", "Path is a directory; use list_repo_files instead.")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc
    if "\x00" in text:
        return reject("read_repo_file", "Binary files are excluded from repository reads.")

    lines = _text_lines(text)
    total = len(lines)
    page_lines = lines[start_line - 1:start_line - 1 + line_count]
    rendered: list[str] = []
    truncated_lines = 0
    for line in page_lines:
        shown, truncated = _truncate_line(line)
        truncated_lines += int(truncated)
        rendered.append(shown)

    last_line = start_line + len(page_lines) - 1
    next_start = last_line + 1 if page_lines and last_line < total else None
    if page_lines:
        header = (
            f"lines {start_line}-{last_line} of {total} total lines; "
            f"next start line: {next_start if next_start is not None else 'none'}"
        )
    else:
        header = (
            f"no lines returned from start line {start_line}; {total} total lines; "
            "next start line: none"
        )

    root = context.repo_root.resolve()
    notes: list[str] = []
    if next_start is not None:
        notes.append(header)
    if truncated_lines:
        notes.append(f"{truncated_lines} line(s) exceeded {_MAX_LINE_BYTES} bytes and were truncated.")
    return ToolResult(
        ok=True,
        data={
            "path": _display(root, path),
            "start_line": start_line,
            "end_line": last_line if page_lines else 0,
            "line_count": len(page_lines),
            "total_lines": total,
            "next_start_line": next_start,
            "truncated_lines": truncated_lines,
            "header": header,
            "content": "\n".join((header, *rendered)),
        },
        truncated=" ".join(notes) if notes else None,
    )


def _git_unavailable(message: str) -> ToolResult:
    return ToolResult(ok=True, data={"available": False, "message": message})


def _run_git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_GIT, *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SEC,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )


def _get_git_summary(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    problem = _reject_unknown(arguments, set())
    if problem is not None:
        return reject("get_git_summary", problem)
    root = resolve_repo_path(context.repo_root, ".")
    if shutil.which("git") is None:
        return _git_unavailable("Git is not installed or not available on PATH.")

    try:
        branch = _run_git(root, "branch", "--show-current")
        if branch.returncode != 0:
            return _git_unavailable("This workspace is not a Git repository.")
        status = _run_git(root, "status", "--short")
        if status.returncode != 0:
            return _git_unavailable("Git status is unavailable for this workspace.")
        log = _run_git(root, "log", "-5", "--oneline")
    except FileNotFoundError:
        return _git_unavailable("Git is not installed or not available on PATH.")
    except (OSError, subprocess.SubprocessError):
        return _git_unavailable("Git could not be read in this workspace.")

    data: dict[str, object] = {
        "available": True,
        "branch": branch.stdout.strip() or "detached HEAD",
        "status": status.stdout.replace("\r\n", "\n").rstrip("\n"),
        "commits": log.stdout.splitlines() if log.returncode == 0 else [],
    }
    if log.returncode != 0:
        data["message"] = "This repository has no commits yet."
    return ToolResult(ok=True, data=data)


TOOLS: dict[str, ToolDef] = {
    "list_repo_files": ToolDef(
        name="list_repo_files",
        description="List one repository directory, skipping excluded and binary paths.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository-relative directory; defaults to the repository root.",
                },
                "page": {
                    "type": "integer",
                    "minimum": 1,
                    "description": f"1-based page of up to {_LIST_PAGE_SIZE} entries.",
                },
            },
            "additionalProperties": False,
        },
        handler=_list_repo_files,
    ),
    "search_repo_code": ToolDef(
        name="search_repo_code",
        description="Search repository text files for a literal substring.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Literal substring to find, including punctuation.",
                },
                "path": {
                    "type": "string",
                    "description": "Repository-relative file or directory; defaults to the repository root.",
                },
                "page": {
                    "type": "integer",
                    "minimum": 1,
                    "description": f"1-based page of up to {_SEARCH_PAGE_SIZE} hits.",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=_search_repo_code,
    ),
    "read_repo_file": ToolDef(
        name="read_repo_file",
        description="Read a page of a repository text file with line counts and a next-page marker.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository-relative file path.",
                },
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "1-based first line of the page; defaults to 1.",
                },
                "line_count": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Number of lines in the page; defaults to 400.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=_read_repo_file,
    ),
    "get_git_summary": ToolDef(
        name="get_git_summary",
        description="Read the current branch, git status and the last five commits without locking Git.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_get_git_summary,
    ),
}

REGISTRY.update(TOOLS)
