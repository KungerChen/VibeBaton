"""Read-only takeover brief for a stopped run. Every string is redacted before the markdown is assembled."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import case_export
from .assistant_tools_repo import is_allowed_relative_path
from .db import StateStore
from .evidence import gate_receipts
from .git_ops import resolve_git_executable
from .run_queries import ReadOnlyRunStore, _open_decisions_with_scope

CHANGED_FILE_LIMIT, _GIT_TIMEOUT_SEC = 50, 10
_GIT_ARGS = ("--no-optional-locks", "-c", "core.quotepath=false")
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}

# Each entry is (English, Chinese). Unknown statuses use the "" entry.
_NEXT_STEPS: dict[str, tuple[tuple[str, str], ...]] = {
    "FAILED": (("Read the failed tasks and gate output, then compare them with the changed files.", "先看失败任务和门禁输出，再对照改动文件。"),
               ("Open the failure diagnosis and recovery preview before you choose how to continue.", "查看失败诊断和恢复预览，再决定如何继续。")),
    "PAUSED": (("Check why the run paused in the recent events and limit usage.", "从最近事件和限额用量确认暂停原因。"),
               ("Review the changed files before you resume.", "恢复运行前先看一遍改动文件。")),
    "WAITING_HUMAN": (("Read each open decision, its reason and the work it blocks.", "逐条查看待决事项、原因和受阻的工作。"),
                      ("Check the related task diff before you decide in Studio.", "先看相关任务的改动，再到 Studio 里做决定。")),
    "READY_FOR_FINAL_GATE": (("Review the run diff and acceptance evidence on the sign-off page.", "在验收页查看整体改动和验收证据。"),),
    "RUNNING": (("The run is still active. Follow its progress and leave its branches and worktrees alone.", "运行仍在进行。先查看进度，不要改动它的分支和工作树。"),),
    "": (("Check the run state and recent events before you act.", "先查看运行状态和最近事件，再决定是否介入。"),),
}


def _clean(value: Any, literals: tuple[re.Pattern[str], ...] | None = None) -> Any:
    """Redact every string in a JSON-compatible value."""
    if literals is None:
        literals = case_export._literal_secret_patterns(None)
    if isinstance(value, str):
        return case_export._replace_secrets(value, literals)[0]
    if isinstance(value, dict):
        return {key: _clean(item, literals) for key, item in value.items()}
    return [_clean(item, literals) for item in value] if isinstance(value, list) else value


def _git(repo_root: Path, *arguments: str) -> str:
    """Return the output of one read-only Git command, or "" when Git cannot answer."""
    try:
        result = subprocess.run([resolve_git_executable(), *_GIT_ARGS, *arguments], cwd=repo_root, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=_GIT_TIMEOUT_SEC, check=False, **_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _markdown(brief: dict[str, Any], zh: bool) -> str:
    """Render an already redacted brief. Multi-line text keeps its first line; the fields hold the rest."""
    def first_line(text: str | None) -> str: return next(iter((text or "").strip().splitlines()), "")
    def section(title: str, rows: list[str]) -> list[str]:
        return ["", f"## {title}", *([f"- {row}" for row in rows] or ["- 无" if zh else "- None"])]

    milestone, changed = brief["current_milestone"], brief["changed_files"]
    tasks = [f"{item['task_id']} {item['title']}: {first_line(item['last_error'])}" for item in brief["failed_tasks"]]
    gates = [f"{item['target_id']}: `{item['command']}` (exit {item['exit_code']})" for item in brief["failed_gates"]]
    decisions = [f"{item['task_id'] or item['milestone_id'] or item['decision_id']}: {first_line(item.get('reason'))}"
                 for item in brief["open_decisions"]]
    files = [f"`{path}`" for path in changed["paths"]]
    if changed["truncated"]:
        files.append(f"共 {changed['total']} 个文件，仅列出前 {len(files)} 个" if zh else
                     f"Showing {len(files)} of {changed['total']} files")
    return "\n".join([
        f"# {'人工接手交接单' if zh else 'Takeover brief'}: {brief['run_id']}", "",
        f"- {'状态' if zh else 'Status'}: {brief['status']}",
        f"- {'分支' if zh else 'Branch'}: {brief['branch'] or '-'} @ {brief['head_sha'] or '-'}",
        f"- {'当前里程碑' if zh else 'Current milestone'}: "
        + (f"{milestone['milestone_id']} {milestone['title']} ({milestone['status']})" if milestone else "-"),
        *section("失败任务" if zh else "Failed tasks", tasks), *section("失败门禁" if zh else "Failed gates", gates),
        *section("待决事项" if zh else "Open decisions", decisions), *section("改动文件" if zh else "Changed files", files),
        *section("建议的下一步" if zh else "Safe next steps", brief["safe_next_steps"]),
    ])


def build_takeover_brief(store: StateStore, repo_root: Path, run_id: str, locale: str) -> dict[str, Any]:
    """Summarize one run for a manual takeover, or return ``{"error": ...}`` when it does not exist."""
    literals = case_export._literal_secret_patterns(None)
    reader, zh = ReadOnlyRunStore(store), locale == "zh"
    run = reader.get_run(run_id)
    if run is None:
        return _clean({"error": f"Run {run_id!r} not found."}, literals)
    tasks, milestones = reader.get_tasks(run_id), reader.get_milestones(run_id)
    current = next((item for item in milestones if item["status"] not in ("PASSED", "COMPLETED")), None)
    # A later receipt for the same command replaces the earlier one, so a repaired gate is not listed.
    latest = {(item["scope"], item["target_id"], item["command"]): item
              for item in gate_receipts(reader.get_events(run_id, limit=-1))}
    # Runs without start_sha predate per-run branches.
    start_sha, branch = run["start_sha"], f"baton/runs/{run_id}" if run["start_sha"] else ""
    head_sha = _git(repo_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").strip() if branch else ""
    names = _git(repo_root, "diff", "--name-only", "--no-renames", "-z", start_sha, head_sha, "--") if head_sha else ""
    paths = [path for path in names.split("\0") if path and is_allowed_relative_path(path)]
    brief = _clean({
        "run_id": run_id, "status": run["status"], "branch": branch, "head_sha": head_sha,
        "current_milestone": {"milestone_id": current["id"], "title": current["title"], "status": current["status"],
                              "branch_name": current["branch_name"]} if current else None,
        "failed_tasks": [{"task_id": task["id"], "milestone_id": task["milestone_id"], "title": task["title"],
                          "attempts": int(task["attempts"] or 0), "branch_name": task["branch_name"] or "",
                          "last_error": task["last_error"] or ""} for task in tasks if task["status"] == "FAILED"],
        "failed_gates": [{key: item[key] for key in ("scope", "target_id", "command", "exit_code", "output_tail")}
                         for item in latest.values() if not item["passed"]],
        "open_decisions": _open_decisions_with_scope(reader, run_id, tasks, milestones),
        "changed_files": {"total": len(paths), "paths": paths[:CHANGED_FILE_LIMIT],
                          "truncated": len(paths) > CHANGED_FILE_LIMIT},
        "safe_next_steps": [step[zh] for step in _NEXT_STEPS.get(run["status"], _NEXT_STEPS[""])],
    }, literals)
    return {**brief, "markdown": _markdown(brief, zh)}
