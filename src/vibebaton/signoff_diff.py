"""Read-only code changes of one run for the sign-off review.

The diff is the two-dot tree difference between a run's ``start_sha`` and
``result_sha``. Files are ranked by facts already recorded in the state store,
the run directory and Git; no model is called and nothing is written.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any, Mapping

from . import git_ops
from .db import StateStore
from .schemas import SchemaValidationError, extract_json_object

# A file with more changed lines than this is left out of the default response.
MAX_FILE_INLINE_LINES = 800
# Changed lines of all files inlined in the default response, in ranked order.
MAX_INLINE_LINES = 6_000
# Characters kept of one diff line.
MAX_LINE_CHARS = 2_000
# Diff lines returned for one file loaded on its own.
MAX_FILE_LINES = 20_000

_QUOTE_PATH = ["-c", "core.quotePath=false"]
_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_STATUSES = {"A": "added", "D": "deleted"}
_LINE_TYPES = {" ": "context", "+": "add", "-": "del"}
_DOC_SUFFIXES = (".md", ".lock", ".gen.ts", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico")
_TEST_SUFFIXES = (".test.ts", ".test.tsx")


class DiffUnavailable(Exception):
    """The run has no diff to show; ``reason`` is ``legacy_run``, ``no_result`` or ``commits_missing``."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class UnknownDiffFile(ValueError):
    """The requested file is not one of the run's changed paths."""


def parse_numstat(text: str) -> dict[str, tuple[int, int] | None]:
    """Map each path of ``diff --numstat -z`` to (additions, deletions), or ``None`` for a binary file."""
    counts: dict[str, tuple[int, int] | None] = {}
    for record in text.split("\0"):
        if record:
            added, deleted, path = record.split("\t", 2)
            counts[path] = None if added == "-" else (int(added), int(deleted))
    return counts


def parse_name_status(text: str) -> dict[str, str]:
    """Map each path of ``diff --name-status -z`` to added, deleted or modified."""
    tokens = text.split("\0")
    return {tokens[i + 1]: _STATUSES.get(tokens[i][:1], "modified") for i in range(0, len(tokens) - 1, 2)}


def parse_patch(text: str, path: str, limit: int = MAX_FILE_LINES) -> tuple[list[dict[str, Any]], bool]:
    """Parse the hunks of one file's unified diff; also return whether lines past ``limit`` were dropped."""
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    starts = [index for index, line in enumerate(lines) if line.startswith("diff --git ")]
    if len(starts) > 1:
        # A path with glob characters is also a pathspec for other files; keep its own section.
        first = next((index for index in starts if lines[index] == f"diff --git a/{path} b/{path}"), starts[0])
        lines = lines[first:next((index for index in starts if index > first), len(lines))]

    hunks: list[dict[str, Any]] = []
    current: list[dict[str, Any]] | None = None
    count = old = new = 0
    for line in lines:
        match = _HUNK_RE.match(line)
        if match is not None:
            if count >= limit:
                return hunks, True
            old, new = int(match[1]), int(match[3])
            current = []
            hunks.append({
                "old_start": old, "old_lines": 1 if match[2] is None else int(match[2]),
                "new_start": new, "new_lines": 1 if match[4] is None else int(match[4]),
                "header": line, "lines": current,
            })
            continue
        kind = _LINE_TYPES.get(line[:1])
        if current is None or kind is None:
            continue  # file headers, "\ No newline at end of file" and the final empty split
        if count >= limit:
            return hunks, True
        entry: dict[str, Any] = {
            "type": kind, "old": None if kind == "add" else old, "new": None if kind == "del" else new,
            "text": line[1:],
        }
        if len(entry["text"]) > MAX_LINE_CHARS:
            entry["text"] = entry["text"][:MAX_LINE_CHARS]
            entry["clipped"] = True
        current.append(entry)
        count += 1
        old += kind != "add"
        new += kind != "del"
    return hunks, False


def parse_log(text: str) -> list[tuple[str, list[str]]]:
    """Split ``log --format=%H%x00%s --name-only -z`` output into (subject, paths) per commit."""
    tokens = text.split("\0")
    commits: list[tuple[str, list[str]]] = []
    index = 0
    while index + 1 < len(tokens):
        subject, paths = tokens[index + 1], []
        index += 2
        # Git starts a commit's path list with a newline; a commit without paths has none.
        if index < len(tokens) and tokens[index].startswith("\n"):
            paths.append(tokens[index][1:])
            index += 1
            while index < len(tokens) and tokens[index] and not _SHA_RE.fullmatch(tokens[index]):
                paths.append(tokens[index])
                index += 1
        commits.append((subject, paths))
    return commits


def file_category(path: str) -> str:
    """Return ``docs`` (documents and generated files), ``test`` or ``production``."""
    name = path.rpartition("/")[2]
    if path.startswith("docs/") or name == "package-lock.json" or name.endswith(_DOC_SUFFIXES):
        return "docs"
    if path.startswith("tests/") or fnmatch.fnmatchcase(name, "test_*.py") or name.endswith(_TEST_SUFFIXES):
        return "test"
    return "production"


def normalize_review_path(value: str, repo: Path) -> str:
    """Bring a reviewer's free-form ``file`` to a repository-relative path."""
    path = value.replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    root = str(repo).replace("\\", "/").rstrip("/") + "/"
    if path.startswith(root):
        path = path[len(root):]
    return re.sub(r":\d+\Z", "", path)


def run_diff(store: StateStore, run: Mapping[str, Any], *, file: str | None = None) -> dict[str, Any]:
    """Return the ranked diff of a run, or only ``file`` with its complete hunks."""
    base, head = run["start_sha"], run["result_sha"]
    if not base:
        raise DiffUnavailable("legacy_run", "The run was recorded without a start commit")
    if not head:
        raise DiffUnavailable("no_result", "The run has no result commit yet")
    repo = Path(run["repo_path"])
    for sha in (base, head):
        if git_ops._run_git_bytes(repo, ["cat-file", "-e", f"{sha}^{{commit}}"], check=False).returncode != 0:
            raise DiffUnavailable("commits_missing", f"Commit {sha} is not in the repository")

    counts = parse_numstat(_git_text(repo, [*_QUOTE_PATH, "diff", "--numstat", "-z", "--no-renames", base, head]))
    statuses = parse_name_status(
        _git_text(repo, [*_QUOTE_PATH, "diff", "--name-status", "-z", "--no-renames", base, head]),
    )
    if file is not None and file not in counts:
        raise UnknownDiffFile("file must be a path changed by this run")
    files = [
        {"path": path, "status": statuses.get(path, "modified"), "binary": pair is None,
         "additions": pair[0] if pair else 0, "deletions": pair[1] if pair else 0}
        for path, pair in counts.items()
    ]
    totals = {"files": len(files), "additions": sum(entry["additions"] for entry in files),
              "deletions": sum(entry["deletions"] for entry in files)}
    _rank(store, run, repo, base, files)
    for entry in files:
        entry.update(hunks=None, deferred=False, truncated=False)
    files.sort(key=lambda entry: (entry["priority"], -(entry["additions"] + entry["deletions"]), entry["path"]))

    if file is not None:
        files = [entry for entry in files if entry["path"] == file]
        if not files[0]["binary"]:
            files[0]["hunks"], files[0]["truncated"] = _patch(repo, base, head, file)
    else:
        inline, overflow = 0, False
        for entry in files:
            changed = entry["additions"] + entry["deletions"]
            if changed <= MAX_FILE_INLINE_LINES and inline + changed > MAX_INLINE_LINES:
                overflow = True
            if overflow or changed > MAX_FILE_INLINE_LINES:
                entry["deferred"] = True
            elif not entry["binary"]:
                entry["hunks"], entry["truncated"] = _patch(repo, base, head, entry["path"])
                inline += changed
    return {"run_id": run["id"], "base_sha": base, "head_sha": head, "totals": totals, "files": files}


def _git_text(repo: Path, args: list[str]) -> str:
    proc = git_ops._run_git_bytes(repo, args, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise git_ops.GitError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc.stdout.decode("utf-8", errors="replace")


def _patch(repo: Path, base: str, head: str, path: str) -> tuple[list[dict[str, Any]], bool]:
    text = _git_text(repo, [
        *_QUOTE_PATH, "diff", "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", "-U3",
        "--src-prefix=a/", "--dst-prefix=b/", base, head, "--", path,
    ])
    return parse_patch(text, path)


def _rank(store: StateStore, run: Mapping[str, Any], repo: Path, base: str, files: list[dict[str, Any]]) -> None:
    """Add ``priority``, ``reasons``, ``task_ids`` and ``milestone_ids`` to each file."""
    run_id = run["id"]
    paths = {entry["path"] for entry in files}
    tasks = store.get_tasks(run_id)
    milestones = store.get_milestones(run_id)
    task_rows = {task["id"]: task for task in tasks}
    order = {("task", task["id"]): index for index, task in enumerate(tasks)}
    order.update({("milestone", milestone["id"]): index for index, milestone in enumerate(milestones)})

    # Attribution and task-level rework come from events; retries reset the task counters.
    file_tasks: dict[str, list[str]] = {}
    change_events: dict[str, int] = {}
    reworked_tasks: set[str] = set()
    for event in store.get_events(run_id, limit=-1):
        task_id = event["task_id"]
        if not task_id:
            continue
        if event["kind"] == "task_review_rejected":
            reworked_tasks.add(task_id)
        elif event["kind"] == "task_changes":
            change_events[task_id] = change_events.get(task_id, 0) + 1
            for path in json.loads(event["payload_json"]).get("changed_files") or []:
                if isinstance(path, str) and path in paths and task_id not in file_tasks.setdefault(path, []):
                    file_tasks[path].append(task_id)
    reworked_tasks.update(task_id for task_id, number in change_events.items() if number >= 2)

    # Every review verdict of the run: the stored ones and each round's raw artifact.
    verdicts: list[tuple[str, str, Any]] = []
    for source, owner, raw in (
        *(("milestone", milestone["id"], milestone["review_json"]) for milestone in milestones),
        *(("task", task["id"], task["last_review_json"]) for task in tasks),
    ):
        try:
            verdicts.append((source, owner, json.loads(raw) if raw else None))
        except ValueError:
            continue
    patterns = [
        ("task", task["id"],
         re.compile(rf"{re.escape(task['id'])}_(review|scene_review|scope_review)_\d+(_call_\d+)?\.json"))
        for task in tasks
    ] + [
        ("milestone", milestone["id"],
         re.compile(rf"milestone_{re.escape(milestone['id'])}_review_r\d+(_call_\d+)?\.json"))
        for milestone in milestones
    ]
    out_dir = repo / ".baton" / "runs" / run_id / "out"
    try:
        names = sorted(child.name for child in out_dir.iterdir())
    except OSError:
        names = []
    for name in names:
        owner = next(((source, owner) for source, owner, pattern in patterns if pattern.fullmatch(name)), None)
        if owner is None:
            continue
        try:
            verdicts.append((*owner, extract_json_object((out_dir / name).read_text(encoding="utf-8"))))
        except (OSError, UnicodeError, SchemaValidationError, ValueError):
            continue
    flagged: dict[str, set[tuple[str, str]]] = {}
    for source, owner, verdict in verdicts:
        issues = verdict.get("blocking_issues") if isinstance(verdict, dict) else None
        for issue in issues if isinstance(issues, list) else []:
            if isinstance(issue, dict) and isinstance(issue.get("file"), str):
                path = normalize_review_path(issue["file"], repo)
                if path in paths:
                    flagged.setdefault(path, set()).add((source, owner))

    # Milestone-level rework: remediation commits on a milestone branch that still exists.
    milestone_rework: dict[str, set[tuple[str, int]]] = {}
    for milestone in milestones:
        if not milestone["branch_name"]:
            continue
        proc = git_ops._run_git_bytes(repo, [
            *_QUOTE_PATH, "log", f"{base}..refs/heads/{milestone['branch_name']}", "--format=%H%x00%s",
            "--name-only", "-z", "--no-renames",
        ], check=False)
        if proc.returncode != 0:
            continue
        prefix = f"fix({milestone['id']}): remediation (round "
        for subject, changed in parse_log(proc.stdout.decode("utf-8", errors="replace")):
            digits = subject[len(prefix):].partition(")")[0]
            if subject.startswith(prefix) and digits.isdecimal():
                for path in changed:
                    if path in paths:
                        milestone_rework.setdefault(path, set()).add((milestone["id"], int(digits)))

    for entry in files:
        path = entry["path"]
        task_ids = file_tasks.get(path, [])
        rounds = sorted(milestone_rework.get(path, ()), key=lambda item: (order[("milestone", item[0])], item[1]))
        category = file_category(path)
        marks: list[dict[str, Any]] = [
            {"kind": "review_flagged", "source": source, "id": owner}
            for source, owner in sorted(flagged.get(path, ()), key=lambda key: (key[0] != "task", order[key]))
        ]
        marks += [{"kind": "reworked", "task_id": task_id} for task_id in task_ids if task_id in reworked_tasks]
        marks += [{"kind": "reworked", "milestone_id": milestone_id, "round": number}
                  for milestone_id, number in rounds]
        if category == "production":
            marks += [{"kind": "core_task", "task_id": task_id} for task_id in task_ids
                      if task_id in task_rows and task_rows[task_id]["tier"] == "critical"]
        kinds = {mark["kind"] for mark in marks}
        entry["priority"] = (1 if "review_flagged" in kinds else 2 if "reworked" in kinds else
                             3 if "core_task" in kinds else 5 if category == "docs" else 4)
        if category != "production":
            marks.append({"kind": category})
        elif not marks:
            marks.append({"kind": "routine"})
        entry["reasons"] = marks
        entry["task_ids"] = task_ids
        owners = {task_rows[task_id]["milestone_id"] for task_id in task_ids if task_id in task_rows}
        owners.update(milestone_id for milestone_id, _ in rounds)
        entry["milestone_ids"] = sorted(
            owners, key=lambda milestone_id: (order.get(("milestone", milestone_id), len(order)), milestone_id),
        )
