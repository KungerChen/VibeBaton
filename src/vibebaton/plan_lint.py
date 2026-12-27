"""Deterministic checks for a registered plan and its verification commands."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
from itertools import combinations, groupby, pairwise, product
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, TypedDict

from .evidence import acceptance_criteria
from .gates import _failing_test_module
from .git_ops import _matches_any_glob
from .schemas import PlanDAG


_Check = Literal["verify_scope", "criterion_unscheduled", "criterion_unbound", "parallel_overlap", "empty_scope"]
_Severity = Literal["warning", "info"]
_VerifyReason = Literal["discover_command", "script_or_package_manager", "ambiguous_module", "unparsed_command"]


class _Finding(TypedDict):
    check: _Check
    severity: _Severity
    milestone_id: str | None
    task_id: str | None
    criterion_id: str | None
    subjects: list[str]
    detail: str


class _Undetermined(TypedDict):
    check: _Check
    task_id: str | None
    reason: _VerifyReason | Literal["rfc_missing", "glob_vs_glob"]


_CheckResult = tuple[list[_Finding], list[_Undetermined]]
# The same keys and rows used by evidence._confirmed_bindings.
_ConfirmedBindings = dict[tuple[int, str], dict[str, Any]]
_COMMAND_SEPARATORS = "();&|\n"
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=")
_SCRIPT_RUNNERS = frozenset({
    "bash", "sh", "zsh", "fish", "cmd", "powershell", "pwsh", "node",
    "npm", "npx", "make", "pnpm", "yarn",
})
_SCRIPT_SUFFIXES = frozenset({".sh", ".bash", ".ps1", ".cmd", ".bat", ".js", ".mjs", ".cjs"})


def _finding(
    check: _Check,
    severity: _Severity,
    detail: str,
    *,
    milestone_id: str | None = None,
    task_id: str | None = None,
    criterion_id: str | None = None,
    subjects: list[str] | None = None,
) -> _Finding:
    return {
        "check": check,
        "severity": severity,
        "milestone_id": milestone_id,
        "task_id": task_id,
        "criterion_id": criterion_id,
        "subjects": subjects or [],
        "detail": detail,
    }


def plan_sha256(plan: PlanDAG) -> str:
    """Hash the canonical UTF-8 JSON representation of the plan."""
    canonical_json = json.dumps(plan.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def _runs_script_or_package_manager(words: list[str]) -> bool:
    program = next((word for word in words if word != "env" and not _ASSIGNMENT.match(word)), "")
    executable = PureWindowsPath(program)
    return executable.stem.lower() in _SCRIPT_RUNNERS or executable.suffix.lower() in _SCRIPT_SUFFIXES


def _unittest_module_path(dotted: str, repo_path: Path) -> tuple[str | None, bool]:
    """Return the existing module path and whether multiple files match."""
    module = _failing_test_module(dotted, [repo_path])
    if module is None:
        return None, False
    relative = module.relative_to(repo_path)
    # The helper picks the longest prefix. A shorter prefix may also name a file at this root.
    if any((repo_path / prefix).with_suffix(".py").is_file() for prefix in relative.parents if prefix.parts):
        return None, True
    return relative.as_posix(), False


def _relative_python_file(reference: str, repo_path: Path) -> str | None:
    relative = PureWindowsPath(reference)
    if relative.anchor:
        return None
    path = relative.as_posix()
    normalized = posixpath.normpath(path)
    if normalized.startswith("../") or not (repo_path / path).is_file():
        return None
    return normalized


def _verify_references(command: str, repo_path: Path) -> tuple[set[str], _VerifyReason | None]:
    lexer = shlex.shlex(command, punctuation_chars=_COMMAND_SEPARATORS + "<>", posix=True)
    lexer.whitespace_split = True
    lexer.whitespace = lexer.whitespace.replace("\n", "")
    lexer.escape = ""  # Keep backslashes in Windows verification paths.
    try:
        tokens = list(lexer)
    except ValueError:
        return set(), "unparsed_command"
    if "discover" in tokens:
        return set(), "discover_command"

    commands = [
        list(words)
        for separator, words in groupby(tokens, key=lambda token: bool(token) and not token.strip(_COMMAND_SEPARATORS))
        if not separator
    ]
    if any(_runs_script_or_package_manager(words) for words in commands):
        return set(), "script_or_package_manager"

    references: set[str] = set()
    for words in commands:
        unittest_start = next(
            (index + 2 for index, pair in enumerate(pairwise(words)) if pair == ("-m", "unittest")), None,
        )
        args = iter(words[unittest_start or 0:])
        for arg in args:
            if arg == "-k" or arg.startswith(("<", ">")):
                next(args, None)
                continue
            reference = arg.partition("::")[0]
            if reference.endswith(".py"):
                relative_path = _relative_python_file(reference, repo_path)
                if relative_path is not None:
                    references.add(relative_path)
            elif unittest_start is not None and all(part.isidentifier() for part in arg.split(".")):
                module_path, ambiguous = _unittest_module_path(arg, repo_path)
                if ambiguous:
                    return set(), "ambiguous_module"
                if module_path is not None:
                    references.add(module_path)
    return references, None


def verify_scope(plan: PlanDAG, repo_path: Path) -> _CheckResult:
    """Find existing tests referenced outside their task's allowed paths."""
    findings: list[_Finding] = []
    undetermined: list[_Undetermined] = []
    for milestone in plan.milestones:
        for task in milestone.tasks:
            if not task.allowed_paths or not task.verify_cmd:
                continue
            references, reason = _verify_references(task.verify_cmd, repo_path)
            if reason is not None:
                undetermined.append({"check": "verify_scope", "task_id": task.id, "reason": reason})
                continue
            outside_scope = sorted(path for path in references if not _matches_any_glob(path, task.allowed_paths))
            if outside_scope:
                findings.append(_finding(
                    "verify_scope", "warning", "The command references existing tests outside the allowed paths.",
                    milestone_id=milestone.id, task_id=task.id, subjects=outside_scope,
                ))
    return findings, undetermined


def criterion_unscheduled(
    plan: PlanDAG, rfc_text: str | None, confirmed_bindings: _ConfirmedBindings,
) -> _CheckResult:
    """Compare RFC criterion bindings with the commands scheduled in the plan."""
    if rfc_text is None:
        return [], [{"check": "criterion_unscheduled", "task_id": None, "reason": "rfc_missing"}]

    scheduled = {command for milestone in plan.milestones for command in milestone.gate_commands}
    scheduled.update(
        task.verify_cmd for milestone in plan.milestones for task in milestone.tasks if task.verify_cmd is not None
    )
    proposals = {
        (binding.criterion_index, binding.criterion_text): binding.gate_commands
        for binding in plan.criterion_bindings if binding.gate_commands
    }
    findings: list[_Finding] = []
    for criterion in acceptance_criteria(rfc_text):
        index = criterion["index"]
        key = (index, criterion["text"])
        criterion_id = f"AC-{index}"
        binding = confirmed_bindings.get(key)
        commands = binding["gate_commands"] if binding is not None else proposals.get(key, [])
        if not commands:
            findings.append(_finding(
                "criterion_unbound", "info", "The criterion has no command binding.", criterion_id=criterion_id,
            ))
            continue
        unscheduled = list(dict.fromkeys(command for command in commands if command not in scheduled))
        if unscheduled:
            findings.append(_finding(
                "criterion_unscheduled", "warning", "The criterion is bound to unscheduled verification commands.",
                criterion_id=criterion_id, subjects=unscheduled,
            ))
    return findings, []


def _ancestors(task_id: str, dependencies: dict[str, list[str]]) -> set[str]:
    pending = list(dependencies[task_id])
    visited: set[str] = set()
    while pending:
        dependency = pending.pop()
        if dependency not in visited:
            visited.add(dependency)
            pending.extend(dependencies.get(dependency, []))
    return visited


def _paths_overlap(left: str, right: str) -> bool | None:
    """Return whether two entries overlap, with None for distinct glob pairs."""
    left_path = PureWindowsPath(left).as_posix()
    right_path = PureWindowsPath(right).as_posix()
    if left_path == right_path:
        return True
    left_is_glob = any(char in left_path for char in "*?[")
    right_is_glob = any(char in right_path for char in "*?[")
    if left_is_glob and right_is_glob:
        return None
    if left_is_glob:
        return left_path.startswith(right_path + "/") or _matches_any_glob(right_path, [left_path])
    if right_is_glob:
        return right_path.startswith(left_path + "/") or _matches_any_glob(left_path, [right_path])
    return left_path.startswith(right_path + "/") or right_path.startswith(left_path + "/")


def parallel_overlap(plan: PlanDAG) -> _CheckResult:
    """Find intersecting allowed paths between tasks that can run together."""
    dependencies = {task.id: task.depends_on for milestone in plan.milestones for task in milestone.tasks}
    findings: list[_Finding] = []
    undetermined: list[_Undetermined] = []
    for milestone in plan.milestones:
        tasks = [task for task in milestone.tasks if task.allowed_paths]
        ancestors = {task.id: _ancestors(task.id, dependencies) for task in tasks}
        unresolved_globs = False
        for left, right in combinations(tasks, 2):
            if left.id in ancestors[right.id] or right.id in ancestors[left.id]:
                continue
            overlapping_paths: set[str] = set()
            for left_path, right_path in product(left.allowed_paths, right.allowed_paths):
                overlap = _paths_overlap(left_path, right_path)
                if overlap is None:
                    unresolved_globs = True
                elif overlap:
                    overlapping_paths.update((left_path, right_path))
            if overlapping_paths:
                findings.append(_finding(
                    "parallel_overlap", "warning", f"The task's allowed paths overlap with parallel task {right.id}.",
                    milestone_id=milestone.id, task_id=left.id, subjects=sorted(overlapping_paths),
                ))
        if unresolved_globs:
            undetermined.append({"check": "parallel_overlap", "task_id": None, "reason": "glob_vs_glob"})
    return findings, undetermined


def empty_scope(plan: PlanDAG, *, lean: bool) -> list[_Finding]:
    """Warn about unrestricted tasks in the standard planning flow."""
    if lean:
        return []
    return [
        _finding(
            "empty_scope", "warning", "An empty allowed_paths list permits edits anywhere in the repository.",
            milestone_id=milestone.id, task_id=task.id,
        )
        for milestone in plan.milestones for task in milestone.tasks if not task.allowed_paths
    ]


def lint_plan(
    plan: PlanDAG,
    *,
    rfc_text: str | None,
    repo_path: Path,
    confirmed_bindings: _ConfirmedBindings,
    lean: bool,
) -> dict:
    """Return the versioned report, using confirmed bindings from the evidence projection."""
    findings: list[_Finding] = []
    undetermined: list[_Undetermined] = []
    for check_findings, check_undetermined in (
        verify_scope(plan, repo_path),
        criterion_unscheduled(plan, rfc_text, confirmed_bindings),
        parallel_overlap(plan),
    ):
        findings.extend(check_findings)
        undetermined.extend(check_undetermined)
    findings.extend(empty_scope(plan, lean=lean))
    return {
        "version": 1,
        "plan_sha256": plan_sha256(plan),
        "findings": findings,
        "undetermined": undetermined,
        "counts": {
            "warning": sum(finding["severity"] == "warning" for finding in findings),
            "info": sum(finding["severity"] == "info" for finding in findings),
            "undetermined": len(undetermined),
        },
    }
