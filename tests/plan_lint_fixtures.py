"""Small plans and temporary worktree files for plan lint tests."""

from __future__ import annotations

from pathlib import Path

from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec


def make_plan(milestones: list[dict]) -> PlanDAG:
    """Fill sparse milestone and task entries with IDs, titles, and schema defaults."""
    entries: list[MilestoneSpec] = []
    for milestone_number, milestone in enumerate(milestones, start=1):
        milestone_id = milestone.get("id", f"M{milestone_number}")
        tasks: list[TaskSpec] = []
        for task_number, task in enumerate(milestone.get("tasks", []), start=1):
            task_id = task.get("id", f"{milestone_id}-T{task_number:02d}")
            tasks.append(TaskSpec.from_dict({"id": task_id, "title": task_id, **task}))
        entries.append(MilestoneSpec(
            id=milestone_id,
            title=milestone.get("title", milestone_id),
            reviewer_role=milestone.get("reviewer_role", "milestone_reviewer"),
            gate_commands=list(milestone.get("gate_commands", [])),
            tasks=tasks,
        ))
    return PlanDAG(rfc_version="v1.0", complexity_tier="M", milestones=entries)


def touch_files(root: Path, rel_paths: list[str]) -> None:
    """Create the target files and their parent directories under a temporary root."""
    for rel_path in rel_paths:
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
