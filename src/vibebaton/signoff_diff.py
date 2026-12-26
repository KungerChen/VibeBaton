"""Read-only code changes of one run for the sign-off review.

The diff is the two-dot tree difference between a run's ``start_sha`` and
``result_sha``. Files are ranked by facts already recorded in the state store,
the run directory and Git; no model is called and nothing is written.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from . import evidence, git_ops
from .review_repair import Contract, NodeKey
from .db import StateStore
from .schemas import SchemaValidationError, extract_json_object

# A file with more changed lines than this is left out of the default response.
MAX_FILE_INLINE_LINES = 800
# Changed lines of all files inlined in the default response, in ranked order.
MAX_INLINE_LINES = 6_000
# Files whose patch the default response reads, in ranked order.
MAX_INLINE_FILES = 200
# Bound the combined old and new file sizes in a patch batch, even for a single very long line.
_MAX_BATCH_BYTES = 4 * 1024 * 1024
# Leave room for executable, options and quoting in Windows' command line.
_MAX_BATCH_PATH_BYTES = 16_000
# Characters kept of one diff line.
MAX_LINE_CHARS = 2_000
# Diff lines returned for one file loaded on its own.
MAX_FILE_LINES = 20_000
# Raw review artifacts larger than this are not read.
MAX_REVIEW_BYTES = 1_048_576

# Raw non-ASCII paths, a blank context line printed as " " whatever the user's configuration, and paths that
# are never globs or pathspec magic.
_GIT_OPTIONS = ["-c", "core.quotePath=false", "-c", "diff.suppressBlankEmpty=false", "--literal-pathspecs"]
_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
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


def parse_raw_numstat(text: str) -> tuple[dict[str, tuple[int, int] | None], dict[str, str]]:
    """Parse ``diff --raw --numstat -z --no-renames`` into (counts, statuses)."""
    records = text.split("\0")
    i = 0
    n = len(records)
    statuses: dict[str, str] = {}
    while i + 1 < n and records[i].startswith(":"):
        status_code = records[i].rsplit(" ", 1)[-1][:1]
        statuses[records[i + 1]] = _STATUSES.get(status_code, "modified")
        i += 2
    counts: dict[str, tuple[int, int] | None] = {}
    while i < n:
        record = records[i]
        if record:
            added, deleted, path = record.split("\t", 2)
            counts[path] = None if added == "-" else (int(added), int(deleted))
        i += 1
    return counts, statuses


def parse_patch(text: str, limit: int = MAX_FILE_LINES) -> tuple[list[dict[str, Any]], bool]:
    """Parse the hunks of one file's unified diff; also return whether lines past ``limit`` were dropped.

    A type change prints two sections for the same path, a deletion and an addition; both are kept.
    """
    hunks: list[dict[str, Any]] = []
    current: list[dict[str, Any]] | None = None
    count = old = new = 0
    for line in text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("diff --git "):
            current = None  # the next section's "---" and "+++" headers belong to no hunk
            continue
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
    """Split ``log --format=%x00%H%x00%s --name-only -z`` output into (subject, paths) per commit.

    Every commit starts with an empty record followed by its SHA and subject; a path is never empty. Git puts
    a newline before a commit's first path.
    """
    records = text.split("\0")
    commits: list[tuple[str, list[str]]] = []
    index = 0
    while index < len(records):
        if not records[index] and index + 2 < len(records):
            commits.append((records[index + 2], []))
            index += 3
            continue
        if records[index] and commits:
            paths = commits[-1][1]
            paths.append(records[index] if paths else records[index].removeprefix("\n"))
        index += 1
    return commits


def file_category(path: str) -> str:
    """Return ``docs`` (documents and generated files), ``test`` or ``production``."""
    name = path.rpartition("/")[2]
    if path.startswith("docs/") or name == "package-lock.json" or name.endswith(_DOC_SUFFIXES):
        return "docs"
    if path.startswith("tests/") or fnmatch.fnmatchcase(name, "test_*.py") or name.endswith(_TEST_SUFFIXES):
        return "test"
    return "production"


def normalize_review_path(value: str, roots: Sequence[str]) -> str | None:
    """Bring a reviewer's free-form ``file`` to a repository-relative path.

    An absolute path loses the first of ``roots`` it starts with (case-insensitively on Windows); one under
    none of them is ``None``.
    """
    path = value.replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    path = re.sub(r":\d+\Z", "", path)
    if not (path.startswith("/") or re.match(r"[A-Za-z]:/", path)):
        return path
    for root in roots:
        prefix = root.replace("\\", "/").rstrip("/") + "/"
        if os.path.normcase(path[:len(prefix)]) == os.path.normcase(prefix):
            return path[len(prefix):]
    return None


def run_diff(store: StateStore, run: Mapping[str, Any], *, file: str | None = None) -> dict[str, Any]:
    """Return the ranked diff of a run, or only ``file`` with its complete hunks."""
    base, head = run["start_sha"], run["result_sha"]
    if not base:
        raise DiffUnavailable("legacy_run", "The run was recorded without a start commit")
    if not head:
        raise DiffUnavailable("no_result", "The run has no result commit yet")
    repo = Path(run["repo_path"])
    for sha in (base, head):
        if any(ch.isspace() for ch in sha):
            raise DiffUnavailable("commits_missing", f"Commit {sha} is not in the repository")
    try:
        proc = git_ops._run_git_bytes(
            repo, ["cat-file", "--batch-check=%(objecttype)"],
            input_bytes=f"{base}^{{commit}}\n{head}^{{commit}}\n".encode("utf-8"),
            check=False,
        )
    except OSError as exc:
        # Git cannot start in a repository directory that no longer exists.
        raise DiffUnavailable("commits_missing", f"The repository cannot be read: {exc}") from exc
    lines = proc.stdout.splitlines() if proc.returncode == 0 else []
    if len(lines) != 2:
        raise DiffUnavailable("commits_missing", f"Commit {base} is not in the repository")
    for sha, line in zip((base, head), lines):
        if line != b"commit":
            raise DiffUnavailable("commits_missing", f"Commit {sha} is not in the repository")

    counts, statuses = parse_raw_numstat(
        _git_text(repo, [*_GIT_OPTIONS, "diff", "--raw", "--numstat", "-z", "--no-renames", base, head]),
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
    tasks = store.get_tasks(run["id"])
    milestones = store.get_milestones(run["id"])
    _rank(store, run, repo, base, files, tasks, milestones)
    for entry in files:
        entry.update(hunks=None, deferred=False, truncated=False)
    files.sort(key=lambda entry: (entry["priority"], -(entry["additions"] + entry["deletions"]), entry["path"]))

    if file is not None:
        files = [entry for entry in files if entry["path"] == file]
        if not files[0]["binary"]:
            files[0]["hunks"], files[0]["truncated"] = _patch(repo, base, head, files[0])
    else:
        pending: list[dict[str, Any]] = []
        inline = 0
        overflow = False
        for entry in files:
            changed = entry["additions"] + entry["deletions"]
            # A binary file or one without changed lines reads no patch and takes no slot.
            reads_patch = not entry["binary"] and 0 < changed <= MAX_FILE_INLINE_LINES
            if reads_patch and (inline + changed > MAX_INLINE_LINES or len(pending) == MAX_INLINE_FILES):
                overflow = True
            if overflow or changed > MAX_FILE_INLINE_LINES:
                entry["deferred"] = True
            elif reads_patch:
                pending.append(entry)
                inline += changed
            elif not entry["binary"]:
                entry["hunks"] = []
        for batch in _patch_batches(repo, base, head, pending):
            _load_batch(repo, base, head, batch)
    return {
        "run_id": run["id"], "base_sha": base, "head_sha": head, "totals": totals,
        "milestones": [
            {"id": milestone["id"], "title": milestone["title"],
             "tasks": [{"id": task["id"], "title": task["title"]} for task in tasks
                       if task["milestone_id"] == milestone["id"]]}
            for milestone in milestones
        ],
        "files": files,
    }


def _git_text(repo: Path, args: list[str]) -> str:
    proc = git_ops._run_git_bytes(repo, args, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise git_ops.GitError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc.stdout.decode("utf-8", errors="replace")


_PATCH_OPTIONS = [
    *_GIT_OPTIONS, "diff", "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", "-U3",
    "--src-prefix=a/", "--dst-prefix=b/",
]


def _patch(repo: Path, base: str, head: str, entry: Mapping[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    if entry["additions"] + entry["deletions"] == 0:
        return [], False  # an empty file added or deleted, or a mode change: Git prints no hunk
    return parse_patch(_git_text(repo, [*_PATCH_OPTIONS, base, head, "--", entry["path"]]))


def _patch_batches(
    repo: Path, base: str, head: str, entries: list[dict[str, Any]],
) -> Iterator[list[dict[str, Any]]]:
    if len(entries) <= 1:
        if entries:
            yield entries
        return

    # Query just the selected blobs. Keep names that cannot be sent on a single line in their own batch.
    requests = [
        (entry["path"], sha) for entry in entries if "\n" not in entry["path"] and "\r" not in entry["path"]
        for sha, absent in ((base, "added"), (head, "deleted")) if entry["status"] != absent
    ]
    sizes: dict[str, int] = {}
    if requests:
        proc = git_ops._run_git_bytes(
            repo, ["cat-file", "--batch-check=%(objectsize)"],
            input_bytes="".join(f"{sha}:{path}\n" for path, sha in requests).encode("utf-8"), check=False,
        )
        records = proc.stdout.splitlines()
        if proc.returncode == 0 and len(records) == len(requests):
            for (path, _), size in zip(requests, records):
                sizes[path] = sizes.get(path, 0) + (int(size) if size.isdigit() else _MAX_BATCH_BYTES)

    batch: list[dict[str, Any]] = []
    content_size = command_size = 0
    for entry in entries:
        path = entry["path"]
        size = sizes.get(path, _MAX_BATCH_BYTES)
        arg_size = len(path.encode("utf-8")) + 3
        if batch and (content_size + size > _MAX_BATCH_BYTES or command_size + arg_size > _MAX_BATCH_PATH_BYTES):
            yield batch
            batch = []
            content_size = command_size = 0
        batch.append(entry)
        content_size += size
        command_size += arg_size
    if batch:
        yield batch


def _load_batch(repo: Path, base: str, head: str, entries: list[dict[str, Any]]) -> None:
    if len(entries) > 1:
        # Git emits its NUL-delimited raw records and patch sections in the same order.
        # Do not split or unquote the filenames printed in the human-readable headers.
        text = _git_text(repo, [
            *_PATCH_OPTIONS, "--raw", "-z", "--patch", base, head, "--", *(entry["path"] for entry in entries),
        ])
        raw, _, patch = text.partition("\0\0")
        fields = raw.split("\0")
        starts = [match.start() for match in re.finditer(r"(?m)^diff --git ", patch)]
        spans: dict[str, tuple[int, int]] = {}
        position = 0
        for info, path in zip(fields[::2], fields[1::2]):
            end = position + (2 if info.endswith(" T") else 1)  # a type change prints delete and add sections
            spans[path] = (position, end)
            position = end
        if position == len(starts) and all(entry["path"] in spans for entry in entries):
            starts.append(len(patch))
            for entry in entries:
                start, end = spans[entry["path"]]
                entry["hunks"], entry["truncated"] = parse_patch(patch[starts[start]:starts[end]])
            return

    # A single path needs no section matching. Also use it for unexpected Git output.
    for entry in entries:
        entry["hunks"], entry["truncated"] = _patch(repo, base, head, entry)


def _rank(
    store: StateStore, run: Mapping[str, Any], repo: Path, base: str, files: list[dict[str, Any]],
    tasks: list[dict[str, Any]], milestones: list[dict[str, Any]],
) -> None:
    """Add ``priority``, ``reasons``, ``task_ids`` and ``milestone_ids`` to each file."""
    run_id = run["id"]
    paths = {entry["path"] for entry in files}
    task_rows = {task["id"]: task for task in tasks}
    order = {("task", task["id"]): index for index, task in enumerate(tasks)}
    order.update({("milestone", milestone["id"]): index for index, milestone in enumerate(milestones)})

    # Attribution and task-level rework come from events; retries reset the task counters.
    file_tasks: dict[str, list[str]] = {}
    change_events: dict[str, int] = {}
    reworked_tasks: set[str] = set()
    events = store.get_events(run_id, limit=-1)
    for event in events:
        task_id = event["task_id"]
        if not task_id:
            continue
        if event["kind"] == "task_review_rejected":
            reworked_tasks.add(task_id)
        elif event["kind"] == "task_changes":
            try:
                payload = json.loads(event["payload_json"])
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            change_events[task_id] = change_events.get(task_id, 0) + 1
            for path in payload.get("changed_files") or []:
                if isinstance(path, str) and path in paths and task_id not in file_tasks.setdefault(path, []):
                    file_tasks[path].append(task_id)
    reworked_tasks.update(task_id for task_id, number in change_events.items() if number >= 2)

    # Every review verdict of the run: the stored ones and each round's raw artifact.
    verdicts: list[tuple[str, str, Any]] = []
    if store.repair_contract(run_id) == Contract.V1:
        index = evidence.ReviewEvidence(repo, run_id, events)
        repair_states = store.list_repair_states(run_id)
        for source, owner in order:
            node = NodeKey(run_id, source, owner)
            state = repair_states.get((source, owner))
            if not state:
                continue
            mid = task_rows[owner]["milestone_id"] if source == "task" else owner
            registered = {a.review.request.review_id for a in state.reviews
                          if index.lookup(a, node, mid)["status"] != "unregistered"}
            # Even if a file has been lost, its registered blocker remains historical risk.
            issues = [{"file": issue.finding.file} for issue in state.issues if issue.first_review_id in registered]
            verdicts.append((source, owner, {"blocking_issues": issues}))
    else:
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
            names = sorted(child.name for child in out_dir.iterdir()) if out_dir.resolve() == out_dir.absolute() else []
        except (OSError, RuntimeError):
            names = []
        for name in names:
            owner = next(((source, owner) for source, owner, pattern in patterns if pattern.fullmatch(name)), None)
            if owner is None:
                continue
            blob = evidence._read_bounded(out_dir / name, limit=MAX_REVIEW_BYTES, strict=True)
            if not blob or blob["truncated"]:
                continue
            try:
                verdicts.append((*owner, extract_json_object(blob["text"])))
            except (SchemaValidationError, ValueError, RecursionError):
                continue

    # Reviewers run in temporary worktrees, so an absolute path starts with the worktree the review came from:
    # a task's own, or the milestone review worktree beside the task worktrees. The repository root also counts.
    worktree_parents = list(dict.fromkeys(
        str(Path(task["worktree_path"]).parent) for task in tasks if task["worktree_path"]
    ))
    roots: dict[tuple[str, str], list[str]] = {
        ("task", task["id"]): [*([task["worktree_path"]] if task["worktree_path"] else []), str(repo)]
        for task in tasks
    }
    roots.update({
        ("milestone", milestone["id"]): [
            *(str(Path(parent) / f"_ms_{milestone['id'].lower()}") for parent in worktree_parents), str(repo),
        ]
        for milestone in milestones
    })
    flagged: dict[str, set[tuple[str, str]]] = {}
    for source, owner, verdict in verdicts:
        issues = verdict.get("blocking_issues") if isinstance(verdict, dict) else None
        for issue in issues if isinstance(issues, list) else []:
            if isinstance(issue, dict) and isinstance(issue.get("file"), str):
                path = normalize_review_path(issue["file"], roots[(source, owner)])
                if path in paths:
                    flagged.setdefault(path, set()).add((source, owner))

    # Milestone-level rework: remediation commits on a milestone branch that still exists.
    milestone_rework: dict[str, set[tuple[str, int]]] = {}
    for milestone in milestones:
        if not milestone["branch_name"]:
            continue
        proc = git_ops._run_git_bytes(repo, [
            *_GIT_OPTIONS, "log", f"{base}..refs/heads/{milestone['branch_name']}", "--format=%x00%H%x00%s",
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
