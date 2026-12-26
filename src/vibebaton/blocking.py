"""How much planned work one open decision or attention item holds up.

A static count over the run's task and milestone rows. It ignores parallelism and time estimates.
"""

from __future__ import annotations

from typing import Any, Iterable

from .evidence import _task_dependencies

_FINISHED = frozenset(("PASSED", "SKIPPED"))


def _unfinished(row: dict[str, Any]) -> bool:
    status = row.get("status")
    return getattr(status, "value", status) not in _FINISHED


def blocked_scope(
    tasks: Iterable[dict[str, Any]], milestones: Iterable[dict[str, Any]], *,
    task_id: str | None, milestone_id: str | None,
) -> dict[str, int]:
    """Count the unfinished work behind a task, a milestone or (with neither) the whole run.

    ``in_milestone`` covers the target's own milestone; the ``later_*`` values cover the unfinished
    milestones after it and their unfinished tasks. Unknown IDs and a run without a plan give zeros.
    """
    tasks = list(tasks)
    ordered = sorted(milestones, key=lambda row: row.get("idx") or 0)
    scope = {"in_milestone": 0, "later_milestones": 0, "later_tasks": 0}

    def unfinished_tasks(target: str) -> list[dict[str, Any]]:
        return [task for task in tasks if task.get("milestone_id") == target and _unfinished(task)]

    waiting = ordered
    if task_id:
        task = next((row for row in tasks if row.get("id") == task_id), None)
        if task is None:
            return scope
        # A decision may name only the task; the task row knows its milestone.
        milestone_id = task.get("milestone_id")
    if task_id or milestone_id:
        position = next((index for index, row in enumerate(ordered) if row.get("id") == milestone_id), None)
        if position is None:
            return scope
        waiting = ordered[position + 1:]

    if task_id:
        # Like the scheduler, follow depends_on only between tasks of the same milestone.
        siblings = [row for row in tasks if row.get("milestone_id") == milestone_id]
        dependencies = [(row.get("id"), _task_dependencies(row)) for row in siblings]
        reached = {task_id}
        frontier = [task_id]
        while frontier:
            current = frontier.pop()
            for dependent, depends_on in dependencies:
                if dependent not in reached and current in depends_on:
                    reached.add(dependent)
                    frontier.append(dependent)
        scope["in_milestone"] = sum(1 for row in siblings if row.get("id") in reached and _unfinished(row))
    elif milestone_id:
        scope["in_milestone"] = len(unfinished_tasks(milestone_id))

    for row in waiting:
        if _unfinished(row):
            scope["later_milestones"] += 1
            scope["later_tasks"] += len(unfinished_tasks(row.get("id")))
    return scope
