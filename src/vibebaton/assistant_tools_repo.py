"""Read-only repository tools for the Studio assistant.

Every path goes through :func:`assistant_tools.resolve_repo_path`, so listing,
search and reads share the same repository boundary, excluded-path rules,
standard OpenSSH private-key names and the binary-file check. Search also skips
a file containing a NUL byte past the shared 8 KiB sniff. Lines are counted with
text-file iterator rules, so an in-line form feed is content rather than a line
break. Long results are paged; each page states its total and the position of
the next page. Importing this module registers its tools in
``assistant_tools.REGISTRY``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path, PureWindowsPath

from . import case_export
from .assistant_boundaries import BOUNDARY_OUTSIDE_WORKSPACE
from .assistant_tools import (
    REGISTRY,
    RepoPathError,
    ToolContext,
    ToolDef,
    ToolResult,
    _check_repo_parts,
    reject,
    resolve_repo_path,
)
from .cli_runner import _which_without_curdir
from .git_ops import resolve_git_executable

# A Studio, daemon or MCP process without a console would flash a terminal window for each child.
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}

_LIST_PAGE_SIZE = 200
_SEARCH_PAGE_SIZE = 100
_DIFF_PAGE_LINES = 200
_MAX_LINE_BYTES = 2000
_MAX_REPO_TEXT_BYTES = 4 * 1024 * 1024
_MAX_SEARCH_FILES = 2000
_MAX_SEARCH_BYTES = 32 * 1024 * 1024
_GIT_TIMEOUT_SEC = 10
_GIT_ARGS = ("--no-optional-locks",)
_COMMIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^@-]+$")
_CONVENTIONS = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".baton/conventions.md")
_CONVENTION_BYTES, _CONVENTION_LINES, _CONVENTION_HEADINGS, _CONVENTION_EXCERPT = 16 * 1024, 120, 20, 1000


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
    return resolve_repo_path(context.repo_root, value)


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
        relative = child.relative_to(root).as_posix()
        try:
            resolved = resolve_repo_path(root, relative)
        except RepoPathError:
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
    scanned_files = 0
    scanned_bytes = 0
    truncated = False
    truncated_reason: str | None = None
    is_single_file = path.is_file()
    sources: Iterator[Path] = iter((path,)) if is_single_file else _walk_text_files(root, path, {path})
    for source in sources:
        if not is_single_file and scanned_files >= _MAX_SEARCH_FILES:
            truncated = True
            truncated_reason = (
                f"Search stopped after scanning {_MAX_SEARCH_FILES} files; "
                "narrow the `path` argument to search deeper."
            )
            break
        scanned_files += 1
        try:
            size = source.stat().st_size
            if size > _MAX_REPO_TEXT_BYTES:
                if is_single_file:
                    return ToolResult(ok=True, data={
                        "query": query,
                        "page": page,
                        "page_size": _SEARCH_PAGE_SIZE,
                        "total": 0,
                        "next_page": None,
                        "hits": [],
                        "message": (
                            f"The selected file exceeds the {_MAX_REPO_TEXT_BYTES}-byte text search limit; "
                            "no content was searched."
                        ),
                    })
                continue
            if not is_single_file and scanned_bytes + size > _MAX_SEARCH_BYTES:
                truncated = True
                truncated_reason = (
                    f"Search stopped after scanning {_MAX_SEARCH_BYTES} bytes; "
                    "narrow the `path` argument to search deeper."
                )
                break
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        scanned_bytes += size
        # The shared sniff only covers the first 8 KiB; a later NUL still marks
        # a binary file and nothing from it may reach the caller.
        if "\x00" in text:
            if is_single_file:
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

    data: dict[str, object] = {
        "query": query,
        "path": _display(root, path),
        "page": page,
        "page_size": _SEARCH_PAGE_SIZE,
        "total": total,
        "next_page": page + 1 if stop < total else None,
        "hits": hits,
    }
    if truncated:
        data["truncated"] = True
    return ToolResult(ok=True, data=data, truncated=truncated_reason)


def read_text_file_page(
    root: Path,
    path: Path,
    start_line: int,
    line_count: int,
    *,
    tool_name: str,
    dir_error: str,
    extra_data: Mapping[str, object] | None = None,
) -> ToolResult:
    """Read one paginated text slice of a resolved repository or worktree file."""
    if path.is_dir():
        return reject(tool_name, dir_error)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc
    if size > _MAX_REPO_TEXT_BYTES:
        return reject(
            tool_name,
            f"File exceeds the {_MAX_REPO_TEXT_BYTES}-byte text read limit ({size} bytes).",
        )
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc
    if "\x00" in text:
        return reject(tool_name, "Binary files are excluded from repository reads.")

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

    notes: list[str] = []
    if next_start is not None:
        notes.append(header)
    if truncated_lines:
        notes.append(f"{truncated_lines} line(s) exceeded {_MAX_LINE_BYTES} bytes and were truncated.")
    data: dict[str, object] = dict(extra_data or ())
    data.update({
        "path": _display(root, path),
        "start_line": start_line,
        "end_line": last_line if page_lines else 0,
        "line_count": len(page_lines),
        "total_lines": total,
        "next_start_line": next_start,
        "truncated_lines": truncated_lines,
        "header": header,
        "content": "\n".join((header, *rendered)),
    })
    return ToolResult(
        ok=True,
        data=data,
        truncated=" ".join(notes) if notes else None,
    )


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

    return read_text_file_page(
        context.repo_root.resolve(),
        path,
        start_line,
        line_count,
        tool_name="read_repo_file",
        dir_error="Path is a directory; use list_repo_files instead.",
    )


def _git_unavailable(message: str) -> ToolResult:
    return ToolResult(ok=True, data={"available": False, "message": message})


def _run_git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [resolve_git_executable(), *_GIT_ARGS, *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SEC,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        **_NO_WINDOW,
    )


def _get_git_summary(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    problem = _reject_unknown(arguments, set())
    if problem is not None:
        return reject("get_git_summary", problem)
    root = resolve_repo_path(context.repo_root, ".")
    if _which_without_curdir("git") is None:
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


def validate_relative_filter_path(raw: str) -> str:
    """Validate an optional repository-relative filter path using the repo boundary rules."""
    if not raw or "\x00" in raw:
        raise RepoPathError("Invalid repository path.")
    requested = PureWindowsPath(raw)
    if requested.anchor:
        raise RepoPathError(
            "Use a relative repository path without a drive or stream name.",
            BOUNDARY_OUTSIDE_WORKSPACE,
        )
    if ":" in raw:
        try:
            _check_repo_parts(PureWindowsPath(raw.split(":", 1)[0]).parts)
        except RepoPathError as exc:
            code = exc.code
        else:
            code = None
        raise RepoPathError(
            "Use a relative repository path without a drive or stream name.",
            code,
        )
    _check_repo_parts(requested.parts)
    return requested.as_posix()


def is_allowed_relative_path(raw_path: str) -> bool:
    try:
        validate_relative_filter_path(raw_path)
    except RepoPathError:
        return False
    return True


def filter_matches(rel_path: str, filter_path: str | None) -> bool:
    if filter_path is None or filter_path == ".":
        return True
    norm = PureWindowsPath(rel_path).as_posix()
    prefix = filter_path.rstrip("/")
    return norm == prefix or norm.startswith(prefix + "/")


def paginate_diff_lines(raw_diff: str, page: int, page_size: int = _DIFF_PAGE_LINES) -> dict[str, object]:
    """Split unified diff text into bounded pages with line-byte truncation."""
    lines = _text_lines(raw_diff.replace("\r\n", "\n"))
    total_lines = len(lines)
    start = (page - 1) * page_size
    slice_lines = lines[start:start + page_size]
    rendered: list[str] = []
    truncated_lines = 0
    for line in slice_lines:
        shown, truncated = _truncate_line(line)
        truncated_lines += int(truncated)
        rendered.append(shown)
    next_page = page + 1 if start + page_size < total_lines else None
    notes: list[str] = []
    if next_page is not None:
        total_pages = (total_lines + page_size - 1) // page_size
        notes.append(f"diff page {page} of {total_pages}; next page: {next_page}")
    if truncated_lines:
        notes.append(f"{truncated_lines} line(s) exceeded {_MAX_LINE_BYTES} bytes and were truncated.")
    return {
        "diff": "\n".join(rendered),
        "page": page,
        "page_size": page_size,
        "total_lines": total_lines,
        "next_page": next_page,
        "truncated_lines": truncated_lines,
        "truncated_note": " ".join(notes) if notes else None,
    }


def _get_git_diff(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read main-workspace working-tree diff or a single commit's diff with boundary filtering."""
    name = "get_git_diff"
    problem = _reject_unknown(arguments, {"commit", "path", "page"})
    if problem is not None:
        return reject(name, problem)

    commit: str | None = None
    if "commit" in arguments:
        raw_commit = arguments.get("commit")
        if (
            not isinstance(raw_commit, str)
            or not raw_commit
            or raw_commit.startswith("-")
            or _COMMIT_REF_RE.fullmatch(raw_commit) is None
        ):
            return reject(name, "`commit` must be a valid Git commit or ref name.")
        commit = raw_commit

    filter_path: str | None = None
    if "path" in arguments:
        raw_path = arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return reject(name, "`path` must be a non-empty string.")
        filter_path = validate_relative_filter_path(raw_path)

    try:
        page = _integer_argument(arguments, "page", 1)
    except _ArgumentError as exc:
        return reject(name, str(exc))

    root = resolve_repo_path(context.repo_root, ".")
    if _which_without_curdir("git") is None:
        return _git_unavailable("Git is not installed or not available on PATH.")

    pathspec: tuple[str, ...] = ("--", filter_path) if filter_path and filter_path != "." else ()
    raw_diff = ""
    allowed_files: list[str] = []
    try:
        head_ok = _run_git(root, "rev-parse", "--verify", "--quiet", "HEAD").returncode == 0
        if not head_ok:
            return _git_unavailable("This repository has no commits yet.")

        if commit is None:
            names_proc = _run_git(root, "-c", "core.quotepath=false", "diff", "--name-only", "-z", "HEAD", *pathspec)
            if names_proc.returncode != 0:
                return _git_unavailable("Git diff is unavailable for this workspace.")
            allowed_files = [
                rel for rel in names_proc.stdout.split("\0")
                if rel and is_allowed_relative_path(rel) and filter_matches(rel, filter_path)
            ]
            if allowed_files:
                diff_proc = _run_git(
                    root, "-c", "core.quotepath=false", "diff", "--no-ext-diff", "HEAD", "--", *allowed_files,
                )
                if diff_proc.returncode == 0:
                    raw_diff = diff_proc.stdout
        else:
            if _run_git(root, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}").returncode != 0:
                return reject(name, f"Commit {commit!r} was not found in this repository.")
            names_proc = _run_git(
                root, "-c", "core.quotepath=false", "diff-tree", "--no-commit-id", "--name-only", "-r", "-z",
                commit, *pathspec,
            )
            if names_proc.returncode != 0:
                return _git_unavailable(f"Git diff could not be read for commit {commit!r}.")
            allowed_files = [
                rel for rel in names_proc.stdout.split("\0")
                if rel and is_allowed_relative_path(rel) and filter_matches(rel, filter_path)
            ]
            if allowed_files:
                diff_proc = _run_git(
                    root, "-c", "core.quotepath=false", "show", "--format=medium", "--no-ext-diff",
                    commit, "--", *allowed_files,
                )
                if diff_proc.returncode == 0:
                    raw_diff = diff_proc.stdout
            else:
                # Return commit metadata header only; omit file stats so excluded paths are never leaked.
                header_proc = _run_git(
                    root, "-c", "core.quotepath=false", "show", "--format=medium", "--no-patch", commit,
                )
                if header_proc.returncode == 0:
                    raw_diff = header_proc.stdout
    except FileNotFoundError:
        return _git_unavailable("Git is not installed or not available on PATH.")
    except (OSError, subprocess.SubprocessError):
        return _git_unavailable("Git diff could not be read in this workspace.")

    paged = paginate_diff_lines(raw_diff, page, _DIFF_PAGE_LINES)
    truncated_note = paged.pop("truncated_note")
    return ToolResult(
        ok=True,
        data={
            "available": True,
            "commit": commit,
            "files": allowed_files,
            **paged,
        },
        truncated=str(truncated_note) if truncated_note else None,
    )


def _get_project_conventions(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    if arguments:
        return reject("get_project_conventions", "This tool takes no arguments.")
    root = context.repo_root.resolve()
    files, missing, skipped, truncated = [], [], [], []
    for relative in _CONVENTIONS:
        try:
            if relative == ".baton/conventions.md":
                path = (root / relative).resolve(strict=True)
                if path != root / relative or not path.is_relative_to(root) or not path.is_file():
                    raise RepoPathError("Repository path is excluded from repository reads.")
            else:
                path = resolve_repo_path(root, relative)
            if not path.is_file():
                raise RepoPathError("Repository path is not a file.")
            with path.open("rb") as source:
                raw = source.read(_CONVENTION_BYTES + 1)
        except (OSError, ValueError, RuntimeError, RepoPathError):
            try:
                is_present = (root / relative).exists() or (root / relative).is_symlink()
            except OSError:
                is_present = True
            (skipped if is_present else missing).append(relative)
            continue
        if b"\x00" in raw:
            skipped.append(relative)
            continue
        raw, over_bytes = raw[:_CONVENTION_BYTES], len(raw) > _CONVENTION_BYTES
        text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        lines = _text_lines(case_export.redact_secrets(text, None)[0])
        lines, over_lines = lines[:_CONVENTION_LINES], len(lines) > _CONVENTION_LINES
        body = "\n".join(lines)
        unfenced = re.sub(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[^\n]*$|\Z)", "", body)
        headings = [m.group(1).strip() for m in re.finditer(r"(?m)^[ \t]*#{1,6}\s+(.+)", unfenced)]
        headings, over_headings = headings[:_CONVENTION_HEADINGS], len(headings) > _CONVENTION_HEADINGS
        excerpt, over_excerpt = body[:_CONVENTION_EXCERPT], len(body) > _CONVENTION_EXCERPT
        files.append({"path": relative, "headings": headings, "excerpt": excerpt})
        if over_bytes or over_lines or over_headings or over_excerpt:
            truncated.append(relative)
    summary = (f"Found {len(files)} of {len(_CONVENTIONS)} convention files" if files
               else "No project convention files found")
    for label, items in (("missing", missing), ("skipped unreadable", skipped), ("truncated", truncated)):
        if items:
            summary += f"; {label}: {', '.join(items)}"
    summary += "."
    return ToolResult(ok=True, data={"files": files, "summary": summary})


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
    "get_git_diff": ToolDef(
        name="get_git_diff",
        description=(
            "Read the main workspace's paginated unified diff against HEAD or the diff of a specific commit, "
            "filtering out excluded and credential paths."
        ),
        parameters={
            "type": "object",
            "properties": {
                "commit": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional Git commit SHA or ref name; omit for current working-tree diff vs HEAD.",
                },
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional repository-relative file or directory path filter.",
                },
                "page": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                    "description": f"1-based page of up to {_DIFF_PAGE_LINES} diff lines.",
                },
            },
            "additionalProperties": False,
        },
        handler=_get_git_diff,
    ),
    "get_project_conventions": ToolDef(
        name="get_project_conventions",
        description="Read existing project convention files with bounded, redacted headings and excerpts.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_get_project_conventions,
    ),
}

REGISTRY.update(TOOLS)
