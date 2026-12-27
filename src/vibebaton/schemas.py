"""Data contracts and strict schema validators for VibeBaton pipelines."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from typing import Any


class RunStatus(StrEnum):
    PENDING = "PENDING"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    WAITING_HUMAN = "WAITING_HUMAN"
    READY_FOR_FINAL_GATE = "READY_FOR_FINAL_GATE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    GATE_CHECKING = "GATE_CHECKING"
    REVIEWING = "REVIEWING"
    COOLDOWN = "COOLDOWN"
    WAITING_HUMAN = "WAITING_HUMAN"
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class TaskTier(StrEnum):
    CRITICAL = "critical"
    ROUTINE = "routine"


class VerdictKind(StrEnum):
    PASS = "PASS"
    MINOR_FIX = "MINOR_FIX"
    MAJOR_REWORK = "MAJOR_REWORK"
    PLAN_AMENDMENT = "PLAN_AMENDMENT"


class SchemaValidationError(ValueError):
    """Raised when an agent artifact violates the expected JSON contract."""


class RunLimitPause(Exception):
    """Stop dispatch and leave the run paused for another allowance."""


def is_reserved_filename(value: str) -> bool:
    return bool(re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]",
                             value.partition(".")[0].rstrip(), re.IGNORECASE))


def is_worktree_id(value: str) -> bool:
    """Whether the ID can name one file and one Git ref component on supported hosts."""
    return bool(
        value and not value.startswith((".", "-")) and not value.lower().endswith((".", ".lock"))
        and ".." not in value and "@{" not in value
        and not re.search(r'[\x00-\x20\x7f/\\:*?"<>|~^\[]', value)
        and not is_reserved_filename(value)
    )


def is_panel_member_id(value: str) -> bool:
    return is_worktree_id(value) and value.casefold() not in {"master_spec", "synthesizer"}


def _string_list(data: dict[str, Any], key: str) -> list[str]:
    items = data.get(key, [])
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise SchemaValidationError(f"{key} must be a list of strings")
    return list(items)


_TASK_DOMAINS = ("backend", "frontend", "copy")


def _default_task_roles(tier: TaskTier) -> tuple[str, str | None]:
    """Return the assignee and reviewer roles a task of ``tier`` gets when the plan names none."""
    if tier == TaskTier.CRITICAL:
        return "critical_executor", None
    return "bulk_worker", "micro_orchestrator"


@dataclass
class TaskSpec:
    id: str
    title: str
    description: str = ""
    tier: TaskTier = TaskTier.ROUTINE
    assignee_role: str = "bulk_worker"
    reviewer_role: str | None = "micro_orchestrator"
    depends_on: list[str] = field(default_factory=list)
    allowed_paths: list[str] = field(default_factory=list)
    golden_example: str | None = None
    acceptance_criteria: list[str] = field(default_factory=list)
    verify_cmd: str | None = None
    max_self_heal: int | None = None
    max_review_rejects: int | None = None
    escalate_role: str = "critical_executor"
    assigned_model: str | None = None
    allocation_reason: str | None = None
    pinned: bool = False
    domain: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskSpec:
        if not isinstance(data, dict):
            raise SchemaValidationError("Task entry must be a JSON object")
        task_id = str(data.get("id", "")).strip()
        title = str(data.get("title", "")).strip()
        if not task_id or not title:
            raise SchemaValidationError("Task must include non-empty 'id' and 'title'")
        if not is_worktree_id(task_id):
            raise SchemaValidationError(f"Invalid task id for a worktree or Git branch: {task_id!r}")

        raw_tier = str(data.get("tier", "routine")).lower().strip()
        try:
            tier = TaskTier(raw_tier)
        except ValueError as exc:
            raise SchemaValidationError(f"Task {task_id}: invalid tier '{raw_tier}'") from exc

        default_assignee, default_reviewer = _default_task_roles(tier)

        raw_domain = data.get("domain")
        domain = raw_domain.strip().lower() if isinstance(raw_domain, str) else None
        assigned_model = data.get("assigned_model")
        allocation_reason = data.get("allocation_reason")
        pinned = data.get("pinned", False)
        if assigned_model is not None and not isinstance(assigned_model, str):
            raise SchemaValidationError(f"Task {task_id}: assigned_model must be a string or null")
        if allocation_reason is not None and not isinstance(allocation_reason, str):
            raise SchemaValidationError(f"Task {task_id}: allocation_reason must be a string or null")
        if not isinstance(pinned, bool):
            raise SchemaValidationError(f"Task {task_id}: pinned must be a boolean")
        for key in ("max_self_heal", "max_review_rejects"):
            value = data.get(key)
            if value is not None and (type(value) is not int or value < 0):
                raise SchemaValidationError(f"Task {task_id}: {key} must be a non-negative integer or null")

        return cls(
            id=task_id,
            title=title,
            description=str(data.get("description", "")),
            tier=tier,
            assignee_role=str(data.get("assignee_role") or data.get("assignee") or default_assignee),
            reviewer_role=(
                None
                if ("reviewer_role" in data and data["reviewer_role"] is None)
                else str(data.get("reviewer_role") or data.get("reviewer") or default_reviewer)
                if (data.get("reviewer_role") or data.get("reviewer") or default_reviewer)
                else None
            ),
            depends_on=_string_list(data, "depends_on"),
            allowed_paths=_string_list(data, "allowed_paths"),
            golden_example=str(data["golden_example"]) if data.get("golden_example") else None,
            acceptance_criteria=_string_list(data, "acceptance_criteria"),
            verify_cmd=str(data["verify_cmd"]) if data.get("verify_cmd") else None,
            max_self_heal=data.get("max_self_heal"),
            max_review_rejects=data.get("max_review_rejects"),
            escalate_role=str(data.get("escalate_role") or data.get("escalate_to") or "critical_executor"),
            assigned_model=assigned_model,
            allocation_reason=allocation_reason,
            pinned=pinned,
            domain=domain if domain in _TASK_DOMAINS else None,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["tier"] = self.tier.value
        if self.domain is None:
            del payload["domain"]
        return payload


@dataclass
class MilestoneSpec:
    id: str
    title: str
    reviewer_role: str = "milestone_reviewer"
    gate_commands: list[str] = field(default_factory=list)
    tasks: list[TaskSpec] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MilestoneSpec:
        if not isinstance(data, dict):
            raise SchemaValidationError("Milestone entry must be a JSON object")
        m_id = str(data.get("id", "")).strip()
        title = str(data.get("title", "")).strip()
        if not m_id or not title:
            raise SchemaValidationError("Milestone must include non-empty 'id' and 'title'")
        if not is_worktree_id(m_id):
            raise SchemaValidationError(f"Invalid milestone id for a Git branch: {m_id!r}")
        raw_tasks = data.get("tasks", [])
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise SchemaValidationError(f"Milestone {m_id} must contain at least one task")
        tasks = [TaskSpec.from_dict(item) for item in raw_tasks]
        return cls(
            id=m_id,
            title=title,
            reviewer_role=str(data.get("reviewer_role") or data.get("reviewer") or "milestone_reviewer"),
            gate_commands=_string_list(data, "gate_commands"),
            tasks=tasks,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "reviewer_role": self.reviewer_role,
            "gate_commands": list(self.gate_commands),
            "tasks": [t.to_dict() for t in self.tasks],
        }


@dataclass
class CriterionBinding:
    criterion_id: str
    criterion_index: int
    criterion_text: str
    gate_commands: list[str]
    source: str
    confirmed: bool = False

    @classmethod
    def from_plan_dict(cls, data: Any) -> CriterionBinding | None:
        """Parse an optional proposal and set its server-owned identity and confirmation status."""
        if not isinstance(data, dict):
            return None
        index = data.get("criterion_index")
        text = data.get("criterion_text")
        commands = data.get("gate_commands")
        if type(index) is not int or index < 1 or not isinstance(text, str) or not text.strip():
            return None
        if not isinstance(commands, list):
            return None
        gate_commands = list(dict.fromkeys(
            command.strip() for command in commands if isinstance(command, str) and command.strip()
        ))
        if not gate_commands:
            return None
        return cls(f"AC-{index}", index, text.strip(), gate_commands, "model_proposed")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlanDAG:
    rfc_version: str
    complexity_tier: str
    milestones: list[MilestoneSpec]
    summary: str = ""
    criterion_bindings: list[CriterionBinding] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlanDAG:
        if not isinstance(data, dict):
            raise SchemaValidationError("PlanDAG root must be a JSON object")
        raw_milestones = data.get("milestones", [])
        if not isinstance(raw_milestones, list) or not raw_milestones:
            raise SchemaValidationError("PlanDAG must contain at least one milestone")

        milestones = [MilestoneSpec.from_dict(m) for m in raw_milestones]
        raw_bindings = data.get("criterion_bindings")
        bindings = []
        if isinstance(raw_bindings, list):
            bindings = [
                binding for item in raw_bindings if (binding := CriterionBinding.from_plan_dict(item)) is not None
            ]
        plan = cls(
            rfc_version=str(data.get("rfc_version", "v1.0")),
            complexity_tier=str(data.get("complexity_tier", "M")).upper(),
            milestones=milestones,
            summary=str(data.get("summary", "")),
            criterion_bindings=bindings,
        )
        plan.validate_graph()
        return plan

    def validate_graph(self) -> None:
        """Ensure unique task IDs and acyclic task dependencies within each milestone."""
        seen_ids: set[str] = set()
        milestone_keys: set[str] = set()
        task_keys: set[str] = set()
        for milestone in self.milestones:
            key = milestone.id.casefold()
            if key in milestone_keys:
                raise SchemaValidationError(f"Duplicate milestone id detected: '{milestone.id}'")
            milestone_keys.add(key)
            for task in milestone.tasks:
                key = task.id.casefold()
                if key in task_keys:
                    raise SchemaValidationError(f"Duplicate task id detected: '{task.id}'")
                task_keys.add(key)
                seen_ids.add(task.id)

            # Topological cycle check inside milestone
            deps = {t.id: set(t.depends_on) for t in milestone.tasks}
            for task_id, dep_set in deps.items():
                unknown = dep_set - seen_ids
                if unknown:
                    raise SchemaValidationError(
                        f"Task '{task_id}' depends on unknown task(s): {sorted(unknown)}"
                    )
            try:
                TopologicalSorter(deps).prepare()
            except CycleError as exc:
                raise SchemaValidationError(f"Dependency cycle detected involving task '{exc.args[1][0]}'") from exc

    def normalize_roles(self, known_roles: Any) -> list[tuple[str, str, str, str | None]]:
        """Replace role names missing from ``known_roles`` with the parser defaults.

        A replacement that is itself unknown is skipped, leaving the existing error path.
        Returns ``(owner, field, old, new)`` for each change.
        """
        changes: list[tuple[str, str, str, str | None]] = []

        def replace_unknown(owner: str, item: Any, name: str, default: str | None) -> None:
            old = getattr(item, name)
            if old is None or old in known_roles or (default is not None and default not in known_roles):
                return
            setattr(item, name, default)
            changes.append((owner, name, old, default))

        for milestone in self.milestones:
            replace_unknown(f"Milestone {milestone.id}", milestone, "reviewer_role", "milestone_reviewer")
            for task in milestone.tasks:
                default_assignee, default_reviewer = _default_task_roles(task.tier)
                replace_unknown(f"Task {task.id}", task, "assignee_role", default_assignee)
                replace_unknown(f"Task {task.id}", task, "reviewer_role", default_reviewer)
                replace_unknown(f"Task {task.id}", task, "escalate_role", "critical_executor")
        return changes

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "rfc_version": self.rfc_version,
            "complexity_tier": self.complexity_tier,
            "summary": self.summary,
            "milestones": [m.to_dict() for m in self.milestones],
        }
        if self.criterion_bindings:
            payload["criterion_bindings"] = [binding.to_dict() for binding in self.criterion_bindings]
        return payload


@dataclass
class BlockingIssue:
    file: str
    message: str
    line: int | None = None
    category: str = "defect"
    suggested_fix: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlockingIssue:
        try:
            line = int(data["line"]) if data.get("line") is not None else None
        except (TypeError, ValueError, OverflowError) as exc:
            raise SchemaValidationError("blocking issue line must be an integer or null") from exc
        return cls(
            file=str(data.get("file", "")),
            message=str(data.get("message", "")),
            line=line,
            category=str(data.get("category", "defect")),
            suggested_fix=str(data.get("suggested_fix", "")),
        )


@dataclass
class DeferredScopeItem:
    """An existing acceptance requirement deferred to milestone integration."""

    criterion_ref: str
    missing_behavior: str
    suggested_paths: list[str]
    verification_hint: str

    @classmethod
    def from_dict(cls, data: object) -> DeferredScopeItem:
        if not isinstance(data, dict):
            raise SchemaValidationError("Deferred scope item must be a JSON object")
        fields: dict[str, str] = {}
        for key in ("criterion_ref", "missing_behavior", "verification_hint"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise SchemaValidationError(f"Deferred scope item {key} must be a non-empty string")
            fields[key] = value.strip()
        if "suggested_paths" not in data:
            raise SchemaValidationError("Deferred scope item requires suggested_paths")
        paths = _string_list(data, "suggested_paths")
        if any(not path.strip() for path in paths):
            raise SchemaValidationError("Deferred scope paths must be non-empty strings")
        return cls(
            criterion_ref=fields["criterion_ref"], missing_behavior=fields["missing_behavior"],
            suggested_paths=[path.strip() for path in paths], verification_hint=fields["verification_hint"],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_KNOWN_LIMITATION_TIERS = frozenset({"known_limitation", "known-limitation", "known limitation", "limitation"})
_SUGGESTION_TIERS = frozenset({"suggestion", "nitpick", "nit"})


def _issue_tier(value: object) -> str:
    """Map a reviewer-supplied tier to blocking, known_limitation or suggestion; anything else blocks."""
    tier = str(value or "").strip().lower()
    if tier in _KNOWN_LIMITATION_TIERS:
        return "known_limitation"
    if tier in _SUGGESTION_TIERS:
        return "suggestion"
    return "blocking"


@dataclass
class ReviewVerdict:
    target_id: str
    reviewer: str
    verdict: VerdictKind
    summary: str = ""
    confidence: float = 0.85
    blocking_issues: list[BlockingIssue] = field(default_factory=list)
    nitpicks: list[str] = field(default_factory=list)
    escalate_reason: str | None = None
    deferred_items: list[DeferredScopeItem] = field(default_factory=list)
    # Failures that need an external process or hook to interleave: reported, never a reason to rework.
    known_limitations: list[BlockingIssue] = field(default_factory=list)
    # The reviewer's rejecting verdict when every issue it listed turned out to be non-blocking.
    downgraded_from: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_target: str = "", default_reviewer: str = "") -> ReviewVerdict:
        if not isinstance(data, dict):
            raise SchemaValidationError("ReviewVerdict must be a JSON object")
        raw_verdict = str(data.get("verdict", "")).upper().strip()
        try:
            verdict = VerdictKind(raw_verdict)
        except ValueError as exc:
            raise SchemaValidationError(f"Invalid review verdict '{raw_verdict}'") from exc

        target = str(data.get("target_id") or default_target)
        if default_target and target != default_target:
            raise SchemaValidationError(f"Review names target {target!r}, expected {default_target!r}")
        issues = data.get("blocking_issues", [])
        if not isinstance(issues, list) or not all(isinstance(item, dict) for item in issues):
            raise SchemaValidationError("blocking_issues must be a list of objects")
        raw_confidence = data.get("confidence", 0.85)
        try:
            confidence = float(raw_confidence)
        except (ValueError, TypeError, OverflowError) as exc:
            raise SchemaValidationError("confidence must be a finite number") from exc
        if isinstance(raw_confidence, bool) or not math.isfinite(confidence):
            raise SchemaValidationError("confidence must be a finite number")
        deferred_items: list[DeferredScopeItem] = []
        raw_deferred = data.get("deferred_items")
        if isinstance(raw_deferred, list):
            for item in raw_deferred:
                try:
                    deferred_items.append(DeferredScopeItem.from_dict(item))
                except SchemaValidationError:
                    continue
        nitpicks = _string_list(data, "nitpicks")
        blocking: list[BlockingIssue] = []
        known: list[BlockingIssue] = []
        for item in issues:
            issue = BlockingIssue.from_dict(item)
            tier = _issue_tier(item.get("tier"))
            if tier == "known_limitation":
                known.append(issue)
            elif tier == "suggestion":
                nitpicks.append(issue.message)
            else:
                blocking.append(issue)
        raw_known = data.get("known_limitations")
        if isinstance(raw_known, list):
            for item in raw_known:
                if isinstance(item, str) and item.strip():
                    known.append(BlockingIssue(file="", message=item.strip(), category="known_limitation"))
                elif isinstance(item, dict):
                    try:
                        known.append(BlockingIssue.from_dict(item))
                    except SchemaValidationError:
                        continue
        downgraded_from = str(data["downgraded_from"]) if data.get("downgraded_from") else None
        if (
            issues and not blocking and verdict in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK)
            and not data.get("escalate_reason")
        ):
            # Only blocking issues may cause rework, so a rejection that lists none of them passes.
            # A reviewer that also asks for escalation keeps its rejection.
            downgraded_from, verdict = verdict.value, VerdictKind.PASS
        return cls(
            target_id=target,
            reviewer=str(data.get("reviewer") or default_reviewer),
            verdict=verdict,
            summary=str(data.get("summary", "")),
            confidence=confidence,
            blocking_issues=blocking,
            nitpicks=nitpicks,
            escalate_reason=str(data["escalate_reason"]) if data.get("escalate_reason") else None,
            deferred_items=deferred_items,
            known_limitations=known,
            downgraded_from=downgraded_from,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["verdict"] = self.verdict.value
        return payload

    def rework_dict(self) -> dict[str, Any]:
        """The review as rework feedback: known limitations are reported elsewhere, not fixed."""
        payload = self.to_dict()
        payload.pop("known_limitations")
        payload.pop("downgraded_from")
        return payload


_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse a JSON object from direct CLI stdout or fenced markdown output."""
    text = raw_text.strip()
    if not text:
        raise SchemaValidationError("Empty output where a JSON object was expected")

    # 1. Try direct JSON parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, RecursionError):
        pass

    # 2. Try markdown ```json ... ``` blocks (prefer the last valid one)
    matches = _FENCE_RE.findall(text)
    for candidate in reversed(matches):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, RecursionError):
            continue

    # 3. Try the outermost slice, then skip prose and whole decoded objects.
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, RecursionError):
            pass

    decoder = json.JSONDecoder()
    last_object: dict[str, Any] | None = None
    while start != -1:
        try:
            parsed, end = decoder.raw_decode(text, start)
        except (json.JSONDecodeError, RecursionError):
            start = text.find("{", start + 1)
            continue
        if isinstance(parsed, dict):
            last_object = parsed
        start = text.find("{", end)
    if last_object is not None:
        return last_object

    raise SchemaValidationError(f"Could not extract a valid JSON object from output: {text[:240]!r}")
