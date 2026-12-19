"""Core async orchestration engine: DAG scheduling, mechanical gates, escalation, and quota cooldowns."""

from __future__ import annotations

import asyncio
import ctypes
import errno
import hashlib
import json
import logging
import os
import posixpath
import re
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, replace
from functools import partial
from itertools import count, takewhile
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator, TypedDict, TypeVar

from vibebaton import RESOURCE_ROOT
from . import credentials, diagnosis, evidence, handoff, model_catalog, plan_lint, pricing, scene_mode, studio_settings
from . import allocation, git_ops, review_repair as rr
from .allocation import compute_step_up_target, parse_model_spec, resolve_task_allocation
from .approval_policy import ApprovalPolicy, derive_preset, normalize_gates, resolve_launch_policy
from .cli_runner import CLIResult, invoke_provider, review_template_error
from .review_repair import (
    Contract, NodeKey, Pending, ReviewContext, ReviewFailure, ReviewInvalid, ReviewRequest,
    compatibility_projection, select_required_issues, summary_deferrals, validate_review,
)
from .cli_runner import run_provider_cli as _default_cli_executor
from .config import (
    BatonConfig,
    FallbackTarget,
    HotReloadConfig,
    ModelCapability,
    ProviderConfig,
    RoleConfig,
    _load_raw_mapping,
    build_model_catalog,
)
from .db import (
    ActiveRunError, ApprovalPolicySnapshot, DecisionKind, RunTerminalError, StateStore, _is_zero_test_gate_error,
    _get_process_creation_marker, _is_lock_token_alive, handoff_reviews, handoff_task, handoff_verification, registered_candidates, run_directory,
)
from .evidence import receipt_payload, record_gate_receipts, run_snapshot_path, summarize_output_text
from .gates import GateSuiteResult, out_of_scope_failing_tests, run_gate_suite
from .git_ops import (
    GitError,
    MergeConflictError,
    MergeResult,
    _is_link_or_reparse,
    _matches_any_glob,
    _run_git,
    _run_git_bytes,
    check_path_whitelist,
    commit_worktree_changes,
    create_backup_tag,
    create_fresh_branch,
    create_worktree,
    ensure_branch,
    ensure_commit_identity,
    ensure_git_ready,
    ensure_runtime_excluded,
    get_diff_against,
    is_git_repository,
    merge_branch_into,
    merge_branch_with_resolver,
    mounted_worktree_shared_dirs,
    remove_worktree,
    resolve_launch_base_sha,
    resolve_ref_sha,
    restore_modified_preset_files,
    revert_disallowed_files,
    validate_worktree_root,
)
from .notifier import AttentionEvent, AttentionNotifier, ChannelResult, should_notify
from .panel_isolation import read_only_cli_flags
from .panel import PANEL_SYNTHESIZED, STAGE_PANEL, build_default_panel_settings, panel_settings_from_plan, run_panel_phase
from .report import compute_run_limit_state
from .rfc_checker import extract_boundary_sections, extract_verification_commands
from .schemas import (
    BlockingIssue,
    CriterionBinding,
    DeferredScopeItem,
    MilestoneSpec,
    PlanDAG,
    ReviewVerdict,
    RunLimitPause,
    RunStatus,
    SchemaValidationError,
    TaskSpec,
    TaskStatus,
    TaskTier,
    VerdictKind,
    extract_json_object,
)
from .workflow_recommend import ReadinessSnapshot, plan_flow, provider_hints


_LOGGER = logging.getLogger(__name__)


def is_leaf_task(plan: PlanDAG, milestone_id: str, task_id: str) -> bool:
    """Return whether the task exists and has no dependents in its milestone."""
    for milestone in plan.milestones:
        if milestone.id == milestone_id:
            return any(task.id == task_id for task in milestone.tasks) and not any(
                task.id != task_id and task_id in task.depends_on for task in milestone.tasks
            )
    return False


def build_policy_scope_note(policy: ApprovalPolicySnapshot) -> str:
    """Request a review of the existing candidate under a recorded policy."""
    return (
        f"Apply the project approval policy v{policy.policy.version} "
        f'(policy_event_id={policy.event_id}, source="policy").\n'
        "Evaluate the correctness, contract, and test quality of the static deliverables within `allowed_paths`. "
        "Return `MINOR_FIX` or `MAJOR_REWORK` for defects within those paths. Return `PLAN_AMENDMENT` "
        "if the gap is ambiguous or requires changing the product scope of the original RFC.\n"
        "On `PASS`, list every remaining cross-path requirement in `deferred_items` "
        "(list of `{criterion_ref, missing_behavior, suggested_paths, verification_hint}`). "
        "Link each item to an existing acceptance criterion and give concrete repository-relative file paths "
        "outside `allowed_paths`. If paths cannot yet be named, record a statement in `summary` in this form:\n"
        "Scope deferred: <criterion_ref> | <missing_behavior> | <verification_hint>"
    )


def _scope_deferral_items(
    verdict: ReviewVerdict, workdir: Path, allowed_paths: list[str], *, v1_summary_items: bool = False,
) -> list[DeferredScopeItem]:
    """Accept only an explicit deferral or unambiguous cross-whitelist items."""
    if verdict.blocking_issues or verdict.escalate_reason:
        return []
    items: list[DeferredScopeItem] = []
    if not verdict.deferred_items:
        try:
            return list(summary_deferrals(verdict.summary))
        except SchemaValidationError:
            return []

    root = workdir.resolve()
    for item in verdict.deferred_items:
        paths: list[str] = []
        for path in item.suggested_paths:
            path = path.replace("\\", "/")
            if path.startswith("/") or re.search(r'[:*?"<>|\x00-\x1f\x7f]', path):
                return []
            relative = posixpath.normpath(path)
            if relative in (".", "..") or relative.startswith("../"):
                return []
            if any(part.casefold() == ".git" or part.endswith((".", " ")) for part in relative.split("/")):
                return []
            try:
                resolved = (root / relative).resolve().relative_to(root)
            except (OSError, RuntimeError, ValueError):
                return []
            if not resolved.parts or any(part.casefold() == ".git" for part in resolved.parts):
                return []
            if any(_matches_any_glob(p, allowed_paths) for p in (relative, resolved.as_posix())):
                return []
            paths.append(relative)
        if not paths:
            if not v1_summary_items:
                return []
            try:
                if item not in summary_deferrals(verdict.summary):
                    return []
            except SchemaValidationError:
                return []
        items.append(replace(item, suggested_paths=list(dict.fromkeys(paths))))
    return items


def _scope_candidate_unchanged(
    workdir: Path, branch: str, candidate_sha: str, milestone_branch: str, allowed_paths: list[str],
) -> bool:
    try:
        return (
            resolve_ref_sha(workdir, "HEAD") == candidate_sha
            and resolve_ref_sha(workdir, f"refs/heads/{branch}") == candidate_sha
            and _run_git(workdir, ["diff", "--quiet", "HEAD", "--"], check=False).returncode == 0
            and check_path_whitelist(workdir, allowed_paths, base_ref=milestone_branch).ok
        )
    except GitError:
        return False


# Replace permission switches in the CLI template before inserting the panel's mode.
_PANEL_CLI_MODES = {
    "--sandbox": ({"--sandbox", "-s"}, {"--full-auto", "--dangerously-bypass-approvals-and-sandbox"}),
    "--permission-mode": ({"--permission-mode"}, {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"}),
    "--approval-mode": ({"--approval-mode"}, {"--yolo", "-y"}),
    "--mode": ({"--mode"}, {"--sandbox", "--no-sandbox", "--dangerously-skip-permissions"}),
}


def _panel_read_only_command(command: list[str], flags: list[str]) -> list[str]:
    value_options, switches = _PANEL_CLI_MODES[flags[0]]
    filtered = command[:1]
    args = iter(command[1:])
    for arg in args:
        if arg == "--":
            filtered.extend((arg, *args))
            break
        name, equals, _ = arg.partition("=")
        if name in value_options:
            if not equals:
                next(args, None)
        elif name not in switches:
            filtered.append(arg)
    position = 2 if filtered[1:2] == ["exec"] else 1
    return [*filtered[:position], *flags, *filtered[position:]]


def _panel_read_only_provider(provider: ProviderConfig, flags: list[str]) -> ProviderConfig:
    """Return a read-only copy of ``provider``; ``agy`` switches to ``stream-json`` over stdin."""
    if not flags:
        return provider
    rewritten = _panel_read_only_command(provider.command, flags)
    stem = PureWindowsPath(rewritten[0]).stem.lower() if rewritten else ""
    if stem != "agy" and flags[:2] != ["--mode", "plan"]:
        return replace(provider, command=rewritten)

    cleaned = rewritten[:1]
    tail: list[str] = []
    args = iter(rewritten[1:])
    for arg in args:
        if arg == "--":
            tail = [arg, *args]
            break
        name, equals, _ = arg.partition("=")
        if name in ("-p", "--print", "--prompt", "--input-format", "--output-format"):
            if not equals:
                next(args, None)
        else:
            cleaned.append(arg)
    cleaned.extend(("--input-format", "stream-json", "--output-format", "stream-json", *tail))
    return replace(provider, command=cleaned, prompt_via="stdin")


# Planner hint for runs the Guided page launched as a small project (medium/large add nothing).
_SMALL_PROJECT_MAX_TASKS = 4
_SMALL_PROJECT_PLAN_RULES = (
    "## Project Size: small\n"
    f"- Use exactly 1 milestone and at most {_SMALL_PROJECT_MAX_TASKS} tasks; merge closely related work.\n"
    "- Set every task's `reviewer_role` to null: there is no per-task review. The milestone "
    "`gate_commands`, the milestone review and the final gate check the work.\n"
    "- The milestone `gate_commands` must include the RFC's verification command(s).\n\n"
)

_SCENE_PLAN_RULES = (
    "## Task domains\n"
    '- Also set every task\'s `domain` to one of "backend", "frontend", "copy". '
    'Use "frontend" for UI components, styles, client-side state and their tests; '
    '"copy" for work whose main output is text for people to read (documentation, README, UI strings '
    'and i18n message files, prompt templates); "backend" for everything else (server code, CLI, scripts, '
    'configuration, data, non-UI tests). When a task mixes kinds, choose the one most of its '
    '`allowed_paths` belong to.\n\n'
)

_MALFORMED_REVIEW_PREFIX = "Reviewer returned malformed JSON"

# Event message for each flow a small Guided run can get (``plan_flow`` reason codes).
_PLAN_FLOW_MESSAGES = {
    "small_rfc_has_verification": (
        "Lean flow: no planning call. critical_executor builds one task; the milestone gate runs the RFC's "
        "verification commands, then the milestone review and the final gate check the work."
    ),
    "panel_mode": "Full flow: a panel run is always planned.",
    "lean_flow_off": "Full flow: the lean flow is switched off for this run.",
    "no_verification_command": "Full flow: the RFC has no verification command the gate can run as written.",
}


_ExceptionT = TypeVar("_ExceptionT", bound=BaseException)


def _caused_by(exc: BaseException, cls: type[_ExceptionT]) -> _ExceptionT | None:
    """Find the original exception through explicit causes and implicit contexts."""
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, cls):
            return current
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return None


def _final_gate_summary(count: int, dev_branch: str, base_branch: str, *, has_gate_receipts: bool) -> str:
    checks = "mechanical gates and AI reviews" if has_gate_receipts else "AI reviews"
    summary = f"All {count} milestone(s) passed {checks} and are merged into '{dev_branch}'. "
    if not has_gate_receipts:
        summary += "No mechanical gate ran in this run. "
    return summary + f"Ready for L0 final gate review before merging to '{base_branch}'."


_FIX_CLI_STATUS_RE = re.compile(r"^Milestone .+ CLI failed \(([^)]+)\):")
_REVIEW_TIER_RULES = (
    "Give every entry in `blocking_issues` a `tier`:\n"
    "- `blocking`: it fails in real use: a defect reachable by a single process in normal order, a broken RFC "
    "contract or acceptance criterion, a security flaw, or a regression of an existing default path. "
    "Only these issues cause rework.\n"
    "- `known_limitation`: it fails only when an external process, a git hook or another user of the "
    "repository happens to run between two steps. It does not block; it is reported in the run summary. "
    "Interleavings the RFC lists as known limitations or as detect-and-report-only are always this tier, never "
    "`blocking`; interleavings the RFC says must be guaranteed stay `blocking`.\n"
    "- `suggestion`: an improvement that is not a defect. It does not block.\n"
    "If no entry is `blocking`, return `PASS`."
)


def _current_milestone_events(events: list[dict[str, Any]], milestone_id: str) -> list[dict[str, Any]]:
    """The milestone's events since its own latest explicit retry. Task retries do not truncate them."""
    return [
        event for event in diagnosis.node_events(events, "milestone", milestone_id)
        if event.get("milestone_id") == milestone_id
    ]


def _latest_repair_round(events: list[dict[str, Any]]) -> Any:
    """The round of the latest milestone fix attempt in ``events``."""
    for event in reversed(events):
        if event.get("kind") in ("milestone_fix_round", "scope_deferred_fix_started"):
            payload = json.loads(event.get("payload_json") or "{}")
            return payload.get("round", 0)
    return 0


def _count_non_voided_repair_rounds(events: list[dict[str, Any]]) -> int:
    """Count started repair rounds for one milestone in the current epoch, including unfinished ones."""
    rounds: list[tuple[Any, str]] = []
    for event in events:
        kind = event.get("kind")
        payload = json.loads(event.get("payload_json") or "{}")
        if kind == "milestone_fix_round":
            rounds.append((payload.get("round"), "unknown"))
        elif kind in ("milestone_fix_applied", "milestone_fix_error") and rounds and rounds[-1][1] == "unknown":
            rounds[-1] = (rounds[-1][0], "applied" if kind == "milestone_fix_applied" else "error")
        elif kind == "milestone_fix_round_voided" and rounds and rounds[-1][1] != "voided":
            if payload.get("round") == rounds[-1][0]:
                rounds[-1] = (rounds[-1][0], "voided")
    return sum(1 for _, outcome in rounds if outcome != "voided")


def milestone_failure_summary(events: list[dict[str, Any]], milestone_id: str) -> str:
    """Name the direct cause of a milestone failure from the current failure epoch.

    Uses the milestone's last fix error, review rejection, or gate failure after the
    milestone's own latest retry; without evidence it keeps the generic wording.
    """
    current = _current_milestone_events(events, milestone_id)
    cause_index = next(
        (index for index in range(len(current) - 1, -1, -1)
         if current[index].get("kind") in ("milestone_fix_error", "milestone_rejected", "milestone_gate_failed")),
        None,
    )
    if cause_index is None:
        return f"Milestone {milestone_id} failed."
    cause = current[cause_index]
    kind = cause.get("kind")
    if kind == "milestone_fix_error":
        fix_round = _latest_repair_round(current[:cause_index])
        status = _FIX_CLI_STATUS_RE.match(cause.get("message") or "")
        if status is not None and status.group(1) in ("stalled", "timeout"):
            outcome = "stalled" if status.group(1) == "stalled" else "timed out"
            return f"Milestone {milestone_id} failed: repair round {fix_round} {outcome}."
        detail = status.group(1) if status is not None else "error"
        return f"Milestone {milestone_id} failed: repair round {fix_round} failed ({detail})."
    if kind == "milestone_rejected":
        rounds = _count_non_voided_repair_rounds(current)
        return f"Milestone {milestone_id} failed: the review rejected it after {rounds} repair round(s)."
    return f"Milestone {milestone_id} failed: milestone gates failed."


def _lean_flow_plan(rfc_text: str) -> PlanDAG:
    """The plan of a lean small run, built from its RFC without a model call.

    One milestone gated by the RFC's own verification commands, holding one task that
    critical_executor builds with no per-task review. The task prompt is built from the plan
    alone, so the description carries the whole RFC.
    """
    commands = extract_verification_commands(rfc_text)
    # The RFC's title line, as the Guided blueprint card reads it.
    title = next((line[2:].strip() for line in rfc_text.splitlines() if line.startswith("# ")), "")
    title = title or "Implement the RFC"
    return PlanDAG.from_dict({
        "complexity_tier": "S",
        "summary": title,
        "milestones": [{
            "id": "M1", "title": title, "reviewer_role": "milestone_reviewer", "gate_commands": commands,
            "tasks": [{
                "id": "T1", "title": title, "tier": "critical",
                "assignee_role": "critical_executor", "reviewer_role": None,
                "depends_on": [], "allowed_paths": [], "verify_cmd": None,
                "description": (
                    "Implement everything the Master RFC below asks for in this one task. Afterwards the "
                    "milestone gate runs the verification commands listed under Acceptance Criteria.\n\n"
                    f"# Master RFC\n\n{rfc_text}"
                ),
                "acceptance_criteria": [
                    "Every goal and acceptance criterion of the Master RFC is met.",
                    *(f"`{command}` succeeds." for command in commands),
                ],
            }],
        }],
    })


class StopRunTimeoutError(TimeoutError):
    """The stop remains requested because the executor has not settled."""


class _ProviderQuotaExhausted(RuntimeError):
    def __init__(self, actor: str, result: CLIResult, *, reason: str = "") -> None:
        detail = reason or result.quota_summary or result.failure_excerpt(300)
        prefix = (
            f"Provider billing/quota balance exhausted for {actor}"
            if result.quota_kind == "billing_exhausted"
            else f"Provider quota exhausted for {actor}"
        )
        super().__init__(prefix + (f": {detail}" if detail else ""))


def _active_pin(seats: tuple[rr.RepairSeat, ...], events: list[dict[str, Any]],
                task_id: str) -> rr.RepairSeat | None:
    """Resolve the lock from the first successful task writer, not a tentative scene."""
    pin = next((seat for seat in seats if seat.source == "pinned" or seat.shadowed_pin), None)
    if not pin or not pin.shadowed_pin:
        return pin
    for event in events:
        if event.get("task_id") != task_id or event["kind"] != "role_completed":
            continue
        data = json.loads(event["payload_json"])
        if data.get("purpose") != "task_execute" or data.get("status") != "ok":
            continue
        if data.get("selection_source") == "scene":
            return None
        writer = rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"])
        return pin if writer == pin.target else None
    return None


def _retained_repair_seat(cfg: BatonConfig, seat: rr.RepairSeat) -> bool:
    # Resolving an override alone would resurrect removed configuration seats.
    t = seat.target
    role = cfg.roles.get(t.role)
    if not role:
        return False
    if seat.source not in ("default", "lineup"):
        return True

    def matches(provider: str, model: str) -> bool:
        try:
            current = rr.RepairTarget.from_spec(t.role, provider, model)
            if seat.allocated:
                return (current.provider, current.model) == (t.provider, t.model)
            return current == t
        except SchemaValidationError:
            return False

    if seat.fallback or seat.allocation_source == "fallback":
        return any(matches(f.provider, f.model) for f in role.fallback if f.model)
    return seat.allocation_source == "plan" or seat.source == "lineup" or matches(role.provider, role.model)


_REPAIR_NOT_STARTED = ("startup_error", "template_error")


def task_review_duty(spec: TaskSpec, *, manual_model: str | None = None,
                     scene_domain: str | None = None, scene_slot: Sequence[str] = (),
                     takeover: rr.TakeoverReason | None = None, upgraded: bool = False) -> rr.ReviewDuty:
    """Capture the original enabled review seat before replacing an executor."""
    return rr.ReviewDuty(spec.reviewer_role, scene_domain, tuple(scene_slot), manual_model,
                         takeover_reason=takeover).triggered(upgraded=upgraded)


def prepare_candidate_merge(workdir: Path, state: rr.NodeState, facts: rr.ProgressFacts,
                            path: rr.MergePath, source_branch: str, target_branch: str) -> rr.NodeState:
    """Under _merge_lock, preview the exact result without advancing either ref."""
    rr.require_progress(state, path, facts)
    intent = git_ops.prepare_merge_intent(workdir, state.candidate, path, source_branch, target_branch)
    return rr.prepare_merge(state, facts, intent)


class _ReviewWaiting(RunLimitPause):
    """A durable review decision already owns the node and its resume action."""


class RepairStopped(RuntimeError):
    """A v1 repair has no safe automatic dispatch left."""


class _WriterChanged(RepairStopped):
    """A failed worker left modifications or an unverifiable checkout."""


@dataclass(frozen=True)
class _RepairCall:
    state: rr.NodeState
    snapshot: rr.RepairSnapshot
    domain: str
    tier: TaskTier
    allowed_files: tuple[str, ...]
    regression: rr.RegressionProof | None
    unchanged: Callable[[], bool] | None
    template: str = ""
    active: rr.NodeState | None = None
    heal_limit: int = 0
    offset: int = 0


class RepairGateFailed(RepairStopped):
    def __init__(self, suite: GateSuiteResult):
        super().__init__(suite.summary_text())
        self.suite = suite


class _NodeModelReassigned(Exception):
    """Internal control signal when a waiting node is manually reassigned to a ready provider."""

    def __init__(self, provider: ProviderConfig, model: str) -> None:
        super().__init__(f"{provider.name}:{model}")
        self.provider = provider
        self.model = model


class _ProviderAuthExpired(_ProviderQuotaExhausted):
    """Every attempted target for the role reported an authentication failure."""

    def __init__(self, provider: str, *, login_cmd: str | None, api_key_env: str | None) -> None:
        self.provider = provider
        self.review_details: dict[str, str] = {}
        self.login_cmd = login_cmd
        self.api_key_env = api_key_env
        message = f"Provider authentication expired for {provider}."
        if login_cmd:
            message += f" Run `{login_cmd}`, then approve to continue."
        elif api_key_env:
            message += f" Check `{api_key_env}`, then approve to continue."
        RuntimeError.__init__(self, message)


class _GateEnvironmentError(RuntimeError):
    """A configured gate command could not start."""

    def __init__(self, command: str, environment_error: str) -> None:
        self.command = command
        self.environment_error = environment_error
        super().__init__(f"Could not start gate `{command}`: {environment_error}")


@dataclass(frozen=True)
class _ReviewCall:
    request: ReviewRequest
    purpose: str
    template: str
    instructions: str
    context_hash: str
    lineup: tuple[str, ...]
    prior: tuple[dict[str, Any], ...]

    def skipped(self, provider: str, model: str, reason: str) -> dict[str, Any]:
        candidate = self.request.candidate
        return dict(provider=provider, model=model, purpose=self.purpose, reason=reason,
                    node_kind=candidate.node.node_kind, target_id=candidate.node.target_id,
                    cycle=candidate.cycle, candidate_id=candidate.candidate_id,
                    review_id=self.request.review_id, review_kind=self.request.review_kind,
                    correction=self.request.correction)


class _ReviewerUnavailable(_ProviderQuotaExhausted):
    """A review call failed on the role and every fallback; nothing was reviewed.

    Handled like quota exhaustion (the run waits for a person) instead of a rejection, which would
    send unchanged work through remediation rounds.
    """

    def __init__(self, actor: str, result: CLIResult, *, category: str = "review_unavailable") -> None:
        self.category = category
        detail = result.failure_excerpt(300)
        RuntimeError.__init__(self, f"Reviewer {actor} could not run ({result.status})" + (f": {detail}" if detail else ""))


class _MalformedReviewVerdict(ReviewVerdict):
    """A synthetic verdict produced when the review response fails schema validation."""


class _TaskCommitError(GitError):
    """``commit_worktree_changes`` failed while sealing a task's changes."""


class ReplanFailureContext(TypedDict):
    run_id: str
    failed_tasks: list[dict[str, Any]]
    last_errors: dict[str, str]
    current_sha: str
    run_summary: str


# Keep the engine's CLI executor hook. The default dispatch resolves the shared runner at call time.
run_provider_cli = _default_cli_executor


@contextmanager
def windows_wake_lock(enabled: bool) -> Iterator[None]:
    """Prevent Windows from entering sleep mode while unattended pipelines are active."""
    if not enabled or sys.platform != "win32":
        yield
        return
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        yield
    finally:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass


def record_model_upgrades(
    store: StateStore, run_id: str, config: BatonConfig, mode: str, overrides: dict[str, str],
    *, credentials_path: Path | None = None, panel_plan: dict[str, Any] | None = None,
    scenes: object = None,
) -> None:
    """Read local snapshots after admission. Diagnostics must never fail a committed launch."""
    with suppress(Exception):
        path = credentials.default_credentials_path(credentials_path)
        cache = model_catalog.resolve_catalog_cache_path(
            path.with_name("model_catalog_cache.json") if credentials_path else None,
        )
        models = model_catalog.get_model_catalog(cache_path=cache)["models"]
        dismissed = set(studio_settings.load_dismissed_model_upgrades(path))
        uses: list[model_catalog.UpgradeUse] = []
        # The runtime parser retains only table entries. Preserve string specs and
        # their original TOML indexes for the same slots as the upgrade editor.
        raw_roles: dict[str, Any] = {}
        if config.source_path and config.source_path.suffix.lower() == ".toml":
            with suppress(OSError, ValueError):
                raw_roles = _load_raw_mapping(config.source_path).get("roles", {})
        for name, role in config.roles.items():
            resolved, _ = config.resolve_role(name, overrides)
            uses.append(model_catalog.UpgradeUse(
                "role", name, overrides.get(name, role.model), resolved.provider, effective_spec=resolved.model,
            ))
            entries = raw_roles.get(name, {}).get("fallback", role.fallback)
            for index, target in enumerate(entries):
                if isinstance(target, str):
                    spec, provider = target, "" if ":" in target else role.provider
                elif isinstance(target, FallbackTarget):
                    spec, provider = target.model, target.provider
                elif isinstance(target, dict) and "model" in target and "provider" in target:
                    spec, provider = str(target["model"]), str(target["provider"])
                else:
                    continue
                uses.append(model_catalog.UpgradeUse("fallback", f"{name}:{index}", spec, provider))

        if mode == "panel":
            panel = panel_settings_from_plan(config.panel, panel_plan) or build_default_panel_settings(
                config
            )
            for member in panel.members:
                uses.append(model_catalog.UpgradeUse("panelist", member.id, member.model, member.provider))
            if panel.synthesizer_model:
                synth_provider = "" if ":" in panel.synthesizer_model else panel.synthesizer_provider
                uses.append(model_catalog.UpgradeUse(
                    "panelist", "panel:synthesizer", panel.synthesizer_model, synth_provider,
                ))

        if isinstance(scenes, dict):
            with suppress(ValueError):
                table = scene_mode.validate_scene_table(scenes.get("table"))
                for scene, lanes in table.items():
                    for lane, specs in lanes.items():
                        for index, spec in enumerate(specs):
                            uses.append(model_catalog.UpgradeUse("scene", f"{scene}:{lane}:{index}", spec))

        upgrades = [item for item in model_catalog.model_upgrades(uses, models) if item["fingerprint"] not in dismissed]
        if upgrades:
            store.log_event(run_id, "model_upgrade_available", payload={"upgrades": upgrades})


def _within_launch(
    snapshot: rr.RepairSnapshot, shown: dict[str, rr.RepairSnapshot] | None, plan_key: str,
) -> rr.RepairSnapshot:
    """Intersect each live route with its own confirmed starting seat, purpose and order."""
    if shown is None:
        return snapshot
    plan = shown.get(plan_key)
    original = {s.start: s for s in plan.slots} if plan else {}
    permitted = plan.authorization.seats if plan else ()
    seats = tuple(s for s in snapshot.authorization.seats if s in permitted or s.source == "pinned")
    slots = []
    for slot in snapshot.slots:
        prior = original.get(slot.start)
        if prior is None:
            continue
        upgrades = tuple(o for o in prior.upgrades if o in slot.upgrades)
        highest = slot.start.effort
        for option in upgrades:
            if replace(option.target, effort=slot.start.effort) == slot.start:
                highest = option.target.effort
        slots.append(replace(
            slot, upgrades=upgrades, highest_effort=highest,
            takeovers=tuple(o for o in prior.takeovers if o in slot.takeovers),
            fallbacks=tuple(t for t in prior.fallbacks if t in slot.fallbacks),
            verified_capability=prior.verified_capability and slot.verified_capability,
            unavailable_reason=slot.unavailable_reason or prior.unavailable_reason,
        ))
    return replace(snapshot, authorization=replace(snapshot.authorization, seats=seats), slots=tuple(slots))


class OrchestrationEngine:
    """Self-hosting 4-tier DAG orchestration engine with hot-reload & quota awareness."""

    def __init__(
        self,
        repo_path: Path,
        config_loader: HotReloadConfig,
        store: StateStore,
        package_root: Path | None = None,
        *,
        credentials_path: Path | None = None,
        notifier: AttentionNotifier | None = None,
    ) -> None:
        self.repo_path = repo_path.resolve()
        self.config_loader = config_loader
        self.store = store
        self.package_root = (package_root or RESOURCE_ROOT).resolve()
        self.credentials_path = credentials_path
        self.notifier = notifier if notifier is not None else AttentionNotifier(credentials_path=self.credentials_path)
        self._attention_run_id: str | None = None
        self._notified_episodes: set[tuple[str, str, str]] = set()
        self._provider_slots: dict[str, set[asyncio.Future[None]]] = {}
        self._merge_lock = asyncio.Lock()
        self._run_children: dict[str, set[asyncio.Task[bool]]] = {}
        self._limited_runs: set[str] = set()
        self._auto_applying: set[str] = set()  # runs continuing after an auto-applied retry
        self._validate_worktree_root(self.cfg.daemon.worktree_root)

    @property
    def cfg(self) -> BatonConfig:
        return self.config_loader.current

    def effective_approval_policy(self, run_id: str) -> ApprovalPolicy:
        """Read the run policy, taking a project baseline on the first legacy read."""
        policy = self.store.effective_approval_policy(run_id)
        if policy is not None:
            return policy
        gates = normalize_gates(self.cfg.policies.require_human_approval_at)
        return self.store.initialize_approval_policy(
            run_id, ApprovalPolicy(gates, derive_preset(gates), 1, "run_baseline", "project_default"),
        )

    def latest_gate_receipt_passed(self, run_id: str, task_id: str, candidate_sha: str) -> bool:
        """Check that the latest task gate actually passed for this candidate."""
        for event in reversed(self.store.get_events(run_id, task_id=task_id, limit=-1)):
            if event["kind"] != "gate_receipt":
                continue
            payload = json.loads(event["payload_json"])
            if payload.get("scope") == "task" and payload.get("target_id") == task_id:
                code = payload.get("exit_code")
                return (
                    bool(candidate_sha) and payload.get("candidate_sha") == candidate_sha
                    and type(code) is int and code == 0
                )
        return False

    @staticmethod
    def run_branch(run_id: str) -> str:
        """Return the dedicated branch containing a lineage run's result."""
        return f"baton/runs/{run_id}"

    def create_run(
        self, rfc_path: Path, *, parent_run_id: str | None = None,
        mode: str = "overnight", plan_path: Path | None = None,
        model_overrides: dict[str, str] | None = None, run_id: str | None = None,
        approval_policy: ApprovalPolicy | None = None,
        guided_launch_selection: dict[str, Any] | None = None,
        cli_panel_plan: dict[str, Any] | None = None,
    ) -> str:
        """Create a lineage run with an immutable RFC and an exact starting ref.

        The DB reservation serializes launches across processes. A revision
        requires its parent to be settled and have a recorded result commit.
        """
        rid = run_id or f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", rid):
            raise ValueError("Invalid run ID")
        source = Path(rfc_path)
        if not source.is_absolute():
            source = self.repo_path / source
        snapshot = run_directory(self.repo_path, rid) / "00_RFC.md"
        branch = self.run_branch(rid)
        config = self.cfg
        configured_base = config.daemon.base_branch
        if parent_run_id is not None and approval_policy is None:
            # The store prefers the parent's baseline within the launch transaction.
            approval_policy = resolve_launch_policy(mode, None, config.policies.require_human_approval_at)
        made_snapshot = False
        branch_target: str | None = None

        def prepare(parent: dict[str, Any] | None) -> tuple[Path, str]:
            nonlocal made_snapshot, branch_target
            if parent is None:
                start_sha = resolve_launch_base_sha(self.repo_path, configured_base)
            else:
                start_sha = resolve_ref_sha(self.repo_path, parent["result_sha"])
            content = source.read_bytes()
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            with snapshot.open("xb") as handle:
                made_snapshot = True
                handle.write(content)
            create_fresh_branch(self.repo_path, branch, start_sha)
            branch_target = start_sha
            return snapshot, start_sha

        try:
            created_run_id = self.store.create_lineage_run(
                self.repo_path, rid, parent_run_id=parent_run_id, mode=mode, plan_path=plan_path,
                model_overrides=model_overrides, prepare=prepare, base_ref=configured_base,
                approval_policy=approval_policy, guided_launch_selection=guided_launch_selection,
            )
        except BaseException:
            if branch_target is not None:
                # Only remove the ref we created, and only if it still points at our starting SHA.
                _run_git(self.repo_path, ["update-ref", "-d", f"refs/heads/{branch}", branch_target], check=False)
            if made_snapshot:
                snapshot.unlink(missing_ok=True)
                with suppress(OSError):
                    snapshot.parent.rmdir()
            raise
        with suppress(Exception):
            ensure_runtime_excluded(self.repo_path, config)
        selection = guided_launch_selection or {}
        record_model_upgrades(
            self.store, created_run_id, config, mode, model_overrides or {}, credentials_path=self.credentials_path,
            panel_plan=cli_panel_plan or selection.get("panel"), scenes=selection.get("scenes"),
        )
        return created_run_id

    async def resume_run(self, run_id: str) -> RunStatus:
        """Resume a nonterminal run after the prior executor has settled."""
        run = self.store.get_run(run_id)
        if not run or Path(run["repo_path"]).resolve() != self.repo_path:
            raise ValueError(f"Run '{run_id}' not found in this repository")
        self.store.resume_run(run_id)
        return await self.execute_run(run_id)

    def finalize_run(self, run_id: str) -> dict[str, Any]:
        """Validate final-gate entry; the caller performs the selected gate action."""
        run = self.store.get_run(run_id)
        if not run or Path(run["repo_path"]).resolve() != self.repo_path:
            raise ValueError(f"Run '{run_id}' not found in this repository")
        if run["status"] in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.SUPERSEDED):
            raise RunTerminalError(run_id, run["status"])
        if self.store.is_stop_requested(run_id):
            raise ActiveRunError(f"Run {run_id} is stopping for replan")
        if run["status"] != RunStatus.READY_FOR_FINAL_GATE:
            raise ValueError(f"Run {run_id} is {run['status']}, not READY_FOR_FINAL_GATE")
        if "final_merge" not in self.effective_approval_policy(run_id).gates:
            raise ValueError("Run approval policy must include final_merge")
        self.store.require_final_delivery(run_id, run["result_sha"])
        return run

    async def stop_run_for_replan(self, run_id: str, *, timeout_sec: float = 30.0) -> ReplanFailureContext:
        """Stop new dispatch, wait for the executor, and return settled failure context.

        A timeout leaves the stop request in place. Retrying after the executor
        drains completes the stop; no terminal state is fabricated on timeout.
        """
        if timeout_sec < 0:
            raise ValueError("timeout_sec must be non-negative")
        run = self.store.get_run(run_id)
        if not run or Path(run["repo_path"]).resolve() != self.repo_path:
            raise ValueError(f"Run '{run_id}' not found in this repository")
        self.store.request_run_stop(run_id)
        deadline = time.monotonic() + timeout_sec
        while not self.store.run_stop_settled(run_id):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StopRunTimeoutError(f"Run {run_id} has not settled; stop remains requested")
            await asyncio.sleep(min(0.1, remaining))
        run = self.store.get_run(run_id)
        if run["status"] == RunStatus.SUPERSEDED:
            sha = run["result_sha"]
        else:
            branch = self.run_branch(run_id) if run["start_sha"] else self.cfg.daemon.dev_branch
            try:
                sha = resolve_ref_sha(self.repo_path, f"refs/heads/{branch}")
            except GitError:
                fallback_ref = (run["result_sha"] or run["start_sha"]) if run["start_sha"] else "HEAD"
                try:
                    sha = resolve_ref_sha(self.repo_path, fallback_ref)
                except GitError as exc:
                    self.store.abort_run_stop(run_id, f"Stop failed to resolve branch '{branch}': {exc}")
                    raise
            self.store.complete_run_stop(run_id, sha)
            sha = self.store.get_run(run_id)["result_sha"]
        try:
            handoff.cleanup_takeover_worktrees(self.store, self.repo_path, self.cfg, run_id, refuse_dirty=False)
        except Exception as exc:
            self.store.log_event(
                run_id, "worktree_cleanup_warning", actor="engine",
                message=f"Could not clean up takeover worktrees after stopping for replan: {exc}",
            )
        tasks = self.store.get_tasks(run_id)
        return {
            "run_id": run_id,
            "failed_tasks": [task for task in tasks if task["status"] == TaskStatus.FAILED],
            "last_errors": {task["id"]: task["last_error"] for task in tasks if task["last_error"]},
            "current_sha": sha,
            "run_summary": self.store.get_run(run_id)["summary"],
        }

    async def _emit_attention(
        self,
        run_id: str,
        category: str,
        severity: str,
        title: str,
        message: str,
        action_hint: str,
        milestone_id: str | None = None,
        task_id: str | None = None,
        wait_sec: float | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Record an attention episode and the outcomes of any enabled deliveries."""
        if self._attention_run_id != run_id:
            self._attention_run_id = run_id
            self._notified_episodes.clear()
        episode = (category, milestone_id or "", task_id or "")
        if episode in self._notified_episodes:
            return
        # Claim the episode before dispatch can yield to a second caller.
        self._notified_episodes.add(episode)
        event = AttentionEvent(run_id, category, severity, title, message, action_hint, milestone_id, task_id)
        channels: list[ChannelResult] = []
        try:
            settings = self.cfg.notifications
            if should_notify(category, settings, wait_sec):
                result = await asyncio.to_thread(self.notifier.notify, event, settings)
                channels = result.channels
        except Exception:
            _LOGGER.warning("Attention notification failed for run %s (%s)", run_id, category)
        finally:
            self.store.log_event(
                run_id,
                "human_attention_required",
                task_id=task_id,
                milestone_id=milestone_id,
                message=message,
                payload={
                    "category": category,
                    "severity": severity,
                    "title": title,
                    "message": message,
                    "action_hint": action_hint,
                    "channels": channels,
                    **(extra or {}),
                },
            )

    async def _stop_if_paused(
        self, run: dict[str, Any] | None, in_flight: Iterable[asyncio.Task[bool]] = (),
    ) -> bool:
        if not run or run["status"] != RunStatus.PAUSED:
            return False
        pending = tuple(in_flight)
        # Replanning drains workers instead of cancelling a gate or merge
        # subprocess that could continue writing after its coroutine exits.
        replan = self.store.is_stop_requested(run["id"])
        if not replan:
            for task in pending:
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if replan:
            return True
        await self._emit_attention(
            run["id"], "paused", "warning", "Run paused", "The run was paused by the user or host.",
            "Resume the run in Studio when ready.",
        )
        return True

    async def _pause_for_limit(
        self,
        run_id: str,
        state: dict[str, Any],
        *,
        role_name: str,
        task_id: str | None,
        milestone_id: str | None,
    ) -> None:
        current_run = self.store.get_run(run_id)
        if (
            not current_run
            or current_run["status"] not in (
                RunStatus.PENDING.value,
                RunStatus.PLANNING.value,
                RunStatus.RUNNING.value,
            )
            or self.store.is_stop_requested(run_id)
        ):
            raise RunLimitPause()

        state = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
        reached = state["reached"]
        if reached is None:
            return

        if reached["limit"] == "max_invocations":
            message = (
                f"Run limit reached: {reached['measured_value']} of "
                f"{reached['limit_value']} model invocations used."
            )
        elif reached["limit"] == "max_model_minutes":
            message = (
                f"Run limit reached: {reached['measured_value']:.1f} of "
                f"{reached['limit_value']:g} model minutes used."
            )
        else:
            message = (
                f"Run limit reached: ${reached['measured_value']:.4f} of "
                f"${reached['limit_value']:g} reported cost used."
            )

        self.store.update_run_status(run_id, RunStatus.PAUSED, summary=message)
        self.store.log_event(
            run_id,
            "limit_reached",
            actor="engine",
            message=message,
            payload={
                "limit": reached["limit"],
                "limit_value": reached["limit_value"],
                "measured_value": reached["measured_value"],
                "unit": reached["unit"],
                "limits": state["limits"],
                "usage": state["usage"],
                "baseline_event_id": state["baseline_event_id"],
                "role": role_name,
                "task_id": task_id,
                "milestone_id": milestone_id,
            },
        )

        await self._emit_attention(
            run_id,
            "paused",
            "warning",
            "Run limit reached",
            message,
            "Resume the run to grant one more allowance, or change the limit in Settings.",
            extra={
                "limit": reached["limit"],
                "limit_value": reached["limit_value"],
                "measured_value": reached["measured_value"],
                "unit": reached["unit"],
            },
        )
        raise RunLimitPause()

    async def _request_human_decision(
        self, run_id: str, milestone_id: str | None, human_prompt: str, *,
        kind: DecisionKind = "general", candidate_sha: str | None = None,
        task_id: str | None = None, duration_sec: float | None = None,
        reason: str | None = None, details: dict[str, Any] | None = None, extra: dict[str, Any] | None = None,
    ) -> None:
        self.effective_approval_policy(run_id)
        self.store.open_decision(
            run_id, kind, milestone_id, task_id, candidate_sha, prompt=human_prompt, duration_sec=duration_sec,
            reason=reason, details=details,
        )
        await self._emit_attention(
            run_id, "waiting_human", "warning", "Human decision required", human_prompt,
            "Review and resolve the blocker in Studio.", milestone_id=milestone_id, task_id=task_id, extra=extra,
        )

    async def _request_auth_decision(
        self, run_id: str, exc: _ProviderAuthExpired, *, milestone_id: str | None = None,
        task_id: str | None = None, candidate_sha: str | None = None, duration_sec: float | None = None,
    ) -> None:
        reason = "auth_expired"
        details = {"provider": exc.provider, "login_cmd": exc.login_cmd, "api_key_env": exc.api_key_env}
        details.update(exc.review_details)
        extra = {"reason": reason, **details}
        self.store.log_event(
            run_id, "provider_auth_expired", actor=exc.provider, milestone_id=milestone_id, task_id=task_id,
            message=str(exc), payload=extra,
        )
        await self._request_human_decision(
            run_id, milestone_id, str(exc), task_id=task_id, candidate_sha=candidate_sha, duration_sec=duration_sec,
            reason=reason, details=details, extra=extra,
        )

    async def _request_gate_environment_decision(
        self, run_id: str, exc: _GateEnvironmentError, *, milestone_id: str,
        task_id: str | None = None, candidate_sha: str | None = None, duration_sec: float | None = None,
    ) -> None:
        reason = "gate_environment_error"
        details = {"command": exc.command, "environment_error": exc.environment_error}
        extra = {"reason": reason, **details}
        self.store.log_event(
            run_id, reason, milestone_id=milestone_id, task_id=task_id, message=str(exc), payload=extra,
        )
        await self._request_human_decision(
            run_id, milestone_id, str(exc), task_id=task_id, candidate_sha=candidate_sha, duration_sec=duration_sec,
            reason=reason, details=details, extra=extra,
        )

    def _latest_approval(
        self,
        run_id: str,
        *,
        task_id: str | None = None,
        milestone_id: str | None = None,
    ) -> dict[str, str] | None:
        # This legacy projection is used only to build scope prompts. Never inject
        # review, authentication or conflict decisions into a v1 worker prompt.
        scope = None
        if self.store.repair_contract(run_id) == Contract.V1:
            if not (task_id or milestone_id):
                return None
            node = NodeKey(run_id, "task" if task_id else "milestone", task_id or milestone_id)
            current = self.store.get_repair_state(node)
            scope = current.approval if current else None
            if not scope or scope.purpose != rr.ApprovalPurpose.SCOPE or not self.store.read_approval(scope):
                return None
        events = self.store.get_events(run_id, limit=-1)
        blocker_idx = -1
        decision_id = None
        prior_reason = ""
        for idx, event in enumerate(events):
            if event["task_id"] != task_id or (task_id is None and event["milestone_id"] != milestone_id):
                continue
            kind = event["kind"]
            if kind == "waiting_human_decision":
                decision_id = json.loads(event["payload_json"]).get("decision_id")
                blocker_idx = idx
                prior_reason = event["message"].strip()
            elif decision_id is None and kind in ("plan_amendment_requested", "git_error", "human_attention_required"):
                blocker_idx = idx
                if task_id is None or kind == "plan_amendment_requested" or not prior_reason:
                    prior_reason = event["message"].strip()
        if blocker_idx < 0:
            return None

        for event in reversed(events[blocker_idx + 1:]):
            if event["kind"] not in ("human_decision", "auto_approved") or event["task_id"] not in (task_id, None):
                continue
            try:
                payload = json.loads(event["payload_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            resolved_id = payload.get("decision_id")
            legacy = resolved_id is None and event["kind"] == "human_decision" and event["milestone_id"] is None
            if scope and (resolved_id != scope.decision_id or decision_id != resolved_id):
                continue
            if resolved_id != decision_id and not legacy:
                continue
            if payload.get("decision") == "approve":
                return {
                    "decision": "approve", "note": str(payload.get("note") or "").strip(),
                    "prior_reason": prior_reason, "source": payload.get("source", "human"),
                }
            return None
        return None

    def _validate_worktree_root(self, raw_root: str) -> Path:
        return validate_worktree_root(self.repo_path, raw_root)

    def _worktree_root(self) -> Path:
        return self._validate_worktree_root(self.cfg.daemon.worktree_root)

    def _runtime_dir(self, run_id: str) -> Path:
        path = run_directory(self.repo_path, run_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @asynccontextmanager
    async def _provider_slot(self, provider: ProviderConfig) -> AsyncIterator[None]:
        """Count existing holders against the current limit, including after a configuration reload."""
        active = self._provider_slots.setdefault(provider.name, set())
        while len(active) >= self.cfg.providers.get(provider.name, provider).max_concurrency:
            await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
        released = asyncio.get_running_loop().create_future()
        active.add(released)
        try:
            yield
        finally:
            active.remove(released)
            released.set_result(None)

    def _load_prompt_template(self, role: RoleConfig) -> str:
        if not role.prompt_file:
            return ""
        raw = role.prompt_file
        rel = Path(raw)
        if (
            rel.is_absolute()
            or rel.anchor
            or raw.startswith(("/", "\\"))
            or not rel.parts
            or rel.parts == (".",)
            or ".." in rel.parts
        ):
            raise ValueError(f"Invalid prompt_file path: {raw!r}")
        roots = (self.repo_path.resolve(), self.package_root.resolve())
        if raw == "prompts/repair_v1_worker.md" and self.package_root == RESOURCE_ROOT:
            roots += (Path(__file__).resolve().parent,)
        for base in roots:
            cur = base
            for part in rel.parts:
                cur = cur / part
                if os.path.lexists(cur) and _is_link_or_reparse(cur):
                    resolved_part = cur.resolve()
                    if not resolved_part.is_relative_to(base) or resolved_part.relative_to(base).parts[:1] == (".git",):
                        raise ValueError(f"prompt_file escapes allowed root: {raw!r}")
            candidate = base / rel
            if os.path.lexists(candidate):
                resolved = candidate.resolve()
                if not resolved.is_relative_to(base) or resolved.relative_to(base).parts[:1] == (".git",):
                    raise ValueError(f"prompt_file escapes allowed root: {raw!r}")
                if not resolved.is_file():
                    raise ValueError(f"prompt_file is not a regular file: {raw!r}")
                return resolved.read_text(encoding="utf-8")
        return ""

    def _check_dispatch_pause(self, run_id: str) -> None:
        if self.store.get_run(run_id)["status"] == RunStatus.PAUSED or self.store.is_stop_requested(run_id):
            raise RunLimitPause()

    def _provider_quota_row(self, provider: str) -> Mapping[str, Any] | None:
        getter = getattr(self.store, "get_provider_quota", None)
        if not callable(getter):
            return None
        row = getter(provider)
        return row if isinstance(row, Mapping) else None

    def _provider_is_billing_exhausted(self, provider: str) -> bool:
        row = self._provider_quota_row(provider)
        return bool(row and row.get("quota_kind") == "billing_exhausted")

    def _reassigned_ready_node_model(
        self,
        run_id: str,
        cfg: BatonConfig,
        current_provider: str,
        *,
        role_name: str,
        task_id: str | None,
        milestone_id: str | None,
        reviewing: bool = False,
    ) -> tuple[ProviderConfig, str] | None:
        events = self.store.get_events(run_id, limit=-1)
        spec: str | None = None
        if task_id:
            nm = diagnosis.node_models(events, "task", task_id)
            spec = nm.review_model if reviewing or role_name in ("micro_orchestrator", "milestone_reviewer") else nm.execute_model
        elif milestone_id:
            nm = diagnosis.node_models(events, "milestone", milestone_id)
            spec = nm.fix_model if role_name in ("critical_executor", "bulk_worker") else nm.review_model
        if not spec:
            return None
        prov = spec.partition(":")[0]
        if prov == current_provider or prov not in cfg.providers:
            return None
        if self.store.get_provider_cooldown(prov) > 0 or self._provider_is_billing_exhausted(prov):
            return None
        new_role, new_provider = cfg.resolve_role(role_name, model_overrides={role_name: spec})
        if new_provider is None:
            return None
        return new_provider, new_role.model

    async def _wait_provider_cooldown(
        self,
        run_id: str,
        provider: str,
        remaining: float,
        *,
        wake_check: Callable[[], bool] | None = None,
    ) -> bool:
        # Interrupt long waits without logging the same cooldown on each poll.
        while remaining > 0:
            if wake_check is not None and wake_check():
                return True
            await asyncio.sleep(min(remaining, 0.5))
            self._check_dispatch_pause(run_id)
            if wake_check is not None and wake_check():
                return True
            remaining = self.store.get_provider_cooldown(provider)
        return False

    async def _dispatch_provider(
        self, run_id: str, cfg: BatonConfig, role_name: str, active_provider: ProviderConfig,
        active_model: str, full_prompt: str, workdir: Path, artifact_key: str, *,
        record_role: bool, task_id: str | None = None, milestone_id: str | None = None,
        skip_on_cooldown: bool = False, preserve_artifacts: bool = False,
        recover_cli_startup_errors: bool = False,
        review_call: _ReviewCall | None = None,
        reserve_repair: Callable[[str], dict[str, Any] | None] | None = None,
        scene_writer: bool = False,
        milestone_wake: Callable[[str, str], None] | None = None,
    ) -> CLIResult | None:
        """Check limits, dispatch under the provider's slot and record the actual attempt."""
        metadata: dict[str, Any] = {}

        def skipped_quota(reason: str) -> None:
            if review_call:
                self.store.log_event(
                    run_id, "review_target_skipped", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                    payload=review_call.skipped(active_provider.name, active_model, reason),
                )

        if review_call:
            self._check_dispatch_pause(run_id)
            if not workdir.is_dir():
                raise NotADirectoryError(workdir)
            if active_provider.type != "http" and active_provider.command:
                # Fixed command providers use the same CLI transport as type=cli.
                flags = read_only_cli_flags(active_provider.command[0])
                active_provider = _panel_read_only_provider(active_provider, flags)
            artifact_key = re.sub(r"[^a-zA-Z0-9_-]", "_", artifact_key)[:36]
            # Dispatch appends only batch-safe ASCII identifiers to this basename.
            root = self._runtime_dir(run_id)
            error = review_template_error(
                active_provider, active_model, workdir=workdir, prompt=full_prompt,
                prompt_file=root / "prompts" / f"{artifact_key}.md",
                output_file=root / "out" / f"{artifact_key}.provider.json",
            )
            if error:
                self.store.log_event(
                    run_id, "review_target_skipped", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                    message=error, payload=review_call.skipped(active_provider.name, active_model, "template_error"),
                )
                return CLIResult("error", 2, "", error, 0, [], failure_kind="template_error")
        rt_dir = self._runtime_dir(run_id)
        prompt_file = rt_dir / "prompts" / f"{artifact_key}.md"
        async with self._provider_slot(active_provider):
            self._check_dispatch_pause(run_id)
            if review_call and self._provider_is_billing_exhausted(active_provider.name):
                skipped_quota("billing_exhausted")
                return CLIResult("rate_limited", 1, "", "Billing exhausted", 0, [],
                                 quota_kind="billing_exhausted", failure_kind="billing_skipped")
            if milestone_wake and (self.store.get_provider_cooldown(active_provider.name) > 0
                                   or self._provider_is_billing_exhausted(active_provider.name)):
                milestone_wake(active_provider.name, active_model)
            # Another in-flight request may set or extend the cooldown while this call waits.
            if skip_on_cooldown and self.store.get_provider_cooldown(active_provider.name) > 0:
                return None
            while not skip_on_cooldown and (cooldown := self.store.get_provider_cooldown(active_provider.name)) > 0:
                if review_call:
                    limits = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
                    if limits["reached"] is not None:
                        await self._pause_for_limit(run_id, limits, role_name=role_name, task_id=task_id,
                                                    milestone_id=milestone_id)
                quota_row = self._provider_quota_row(active_provider.name)
                reset_at_val = float(quota_row.get("reset_at") or 0.0) if quota_row else 0.0
                max_sleep = cfg.policies.max_quota_sleep_sec
                if reset_at_val > 0.0 and cooldown > max_sleep:
                    skipped_quota("cooldown_exceeded")
                    raise _ProviderQuotaExhausted(
                        f"{active_provider.name}:{active_model}",
                        CLIResult(
                            "rate_limited",
                            1,
                            "",
                            str(quota_row.get("rate_limit_summary") or "") if quota_row else "",
                            0.0,
                            [],
                            quota_kind="window_cooldown",
                            reset_at=reset_at_val,
                            reliable_reset=True,
                        ),
                        reason=(
                            f"cooldown {cooldown:.0f}s until reset exceeds "
                            f"policies.max_quota_sleep_sec ({max_sleep}s)"
                        ),
                    )
                if (review_call or reserve_repair or max_sleep > 0) and cooldown > max_sleep:
                    skipped_quota("cooldown_exceeded")
                    raise _ProviderQuotaExhausted(
                        f"{active_provider.name}:{active_model}",
                        CLIResult(
                            "rate_limited",
                            1,
                            "",
                            str(quota_row.get("rate_limit_summary") or "") if quota_row else "",
                            0.0,
                            [],
                            quota_kind="window_cooldown",
                        ),
                        reason=f"cooldown {cooldown:.0f}s exceeds policies.max_quota_sleep_sec ({max_sleep}s)",
                    )
                task = self.store.get_task(run_id, task_id) if task_id else None
                if task is not None:
                    self.store.update_task(run_id, task_id, status=TaskStatus.COOLDOWN)
                has_reset = reset_at_val > 0.0
                if has_reset:
                    wait_event_kind = "quota_waiting_until_reset"
                    message = f"Sleeping {cooldown:.1f}s until {active_provider.name} quota resets"
                    wait_payload: dict[str, Any] = {
                        "provider": active_provider.name,
                        "model": active_model,
                        "wait_sec": cooldown,
                        "reset_at": reset_at_val,
                    }
                else:
                    wait_event_kind = "quota_cooldown_wait"
                    message = f"Waiting {cooldown:.1f}s for {active_provider.name} quota cooldown"
                    wait_payload = {"wait_sec": cooldown}
                self.store.log_event(
                    run_id,
                    wait_event_kind,
                    actor=active_provider.name,
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=message,
                    payload=wait_payload,
                )
                reassigned: tuple[ProviderConfig, str] | None = None

                wait_start = time.monotonic()

                def wake_on_reassigned() -> bool:
                    nonlocal reassigned
                    if milestone_wake:
                        # The effective lock may have changed before the old provider's timeout.
                        milestone_wake(active_provider.name, active_model)
                        return False
                    if review_call or reserve_repair:
                        left = self.store.get_provider_cooldown(active_provider.name)
                        if left and time.monotonic() - wait_start + left > max_sleep + 0.01:
                            skipped_quota("cooldown_exceeded")
                            raise _ProviderQuotaExhausted(
                                f"{active_provider.name}:{active_model}",
                                CLIResult("rate_limited", 1, "", "Provider wait limit exceeded", 0, []),
                            )
                    if review_call:
                        return False  # A seat override applies to the next review request.
                    reassigned = self._reassigned_ready_node_model(
                        run_id,
                        cfg,
                        active_provider.name,
                        role_name=role_name,
                        reviewing=review_call is not None,
                        task_id=task_id,
                        milestone_id=milestone_id,
                    )
                    return reassigned is not None

                try:
                    if cooldown >= cfg.notifications.on_long_cooldown_sec > 0:
                        wait_task = self._wait_provider_cooldown(
                            run_id, active_provider.name, cooldown, wake_check=wake_on_reassigned,
                        )
                        woken_early, _ = await asyncio.gather(
                            wait_task,
                            self._emit_attention(
                                run_id, "long_cooldown", "warning", "Provider quota cooldown", message,
                                "The run will retry automatically after the cooldown.",
                                milestone_id=milestone_id, task_id=task_id, wait_sec=cooldown,
                            ),
                        )
                    else:
                        woken_early = await self._wait_provider_cooldown(
                            run_id, active_provider.name, cooldown, wake_check=wake_on_reassigned,
                        )
                finally:
                    if self._attention_run_id == run_id:
                        self._notified_episodes.discard(("long_cooldown", milestone_id or "", task_id or ""))
                    if task is not None:
                        self.store.update_task(run_id, task["id"], status=task["status"])
                if woken_early and reassigned is not None:
                    raise _NodeModelReassigned(reassigned[0], reassigned[1])

            if review_call and self._provider_is_billing_exhausted(active_provider.name):
                skipped_quota("billing_exhausted")
                return CLIResult("rate_limited", 1, "", "Billing exhausted", 0, [],
                                 quota_kind="billing_exhausted", failure_kind="billing_skipped")
            if not review_call and run_id in self._limited_runs:
                state = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
                if state["reached"] is not None:
                    await self._pause_for_limit(
                        run_id,
                        state,
                        role_name=role_name,
                        task_id=task_id,
                        milestone_id=milestone_id,
                    )
            if review_call:
                req = review_call.request
                call_id = uuid.uuid4().hex
                metadata = dict(call_id=call_id, purpose=review_call.purpose, template_version=1,
                                template=review_call.template,
                                template_sha256=hashlib.sha256(review_call.instructions.encode()).hexdigest(),
                                role=role_name, provider=active_provider.name, model=active_model)
                metadata.update(context_hash=review_call.context_hash, lineup=list(review_call.lineup))
                if resolve_ref_sha(workdir, "HEAD") != req.candidate.candidate_sha:
                    raise SchemaValidationError("Review candidate changed before dispatch")
                branch = self._review_workspace(workdir, req.candidate.tree_sha)
                with self.store.review_dispatch(
                    req, expected_attempts=sum(c["correction"] == req.correction for c in review_call.prior),
                    actor=f"{role_name}:{active_model}", task_id=task_id, milestone_id=milestone_id,
                    message=f"Invoking {role_name} ({active_provider.name}/{active_model})", payload=metadata,
                ) as attempt:
                    if attempt is not None:
                        request_hash = hashlib.sha256(req.review_id.encode()).hexdigest()[:8]
                        cycle = str(req.candidate.cycle)[-19:]
                        artifact_key = (f"{artifact_key}_c{cycle}_{request_hash}_x{req.correction}"
                                        f"_a{attempt}_{call_id}")
                        metadata["artifact_key"] = artifact_key
                        prompt_file = rt_dir / "prompts" / f"{artifact_key}.md"
                        prompt_file.parent.mkdir(parents=True, exist_ok=True)
                        if any(os.path.lexists(rt_dir / "out" / f"{artifact_key}{suffix}")
                               for suffix in (".json", ".provider.json")):
                            raise FileExistsError(artifact_key)
                        with prompt_file.with_suffix(".template").open("xb") as stream:
                            stream.write(review_call.instructions.encode())
                        with prompt_file.open("x", encoding="utf-8") as stream:
                            stream.write(full_prompt)
                if attempt is None:
                    await self._pause_for_limit(
                        run_id, compute_run_limit_state(self.store.get_events(run_id, limit=-1)),
                        role_name=role_name, task_id=task_id, milestone_id=milestone_id,
                    )
                    raise RunLimitPause()
            elif preserve_artifacts:
                # Keep the logical key for the first dispatch. Reserve a new prompt file
                # for each later dispatch, including when an interrupted attempt resumes.
                base_key = artifact_key
                prompt_file.parent.mkdir(parents=True, exist_ok=True)
                for dispatch_number in count(2):
                    try:
                        stream = prompt_file.open("x", encoding="utf-8")
                    except FileExistsError:
                        artifact_key = f"{base_key}_call_{dispatch_number}"
                        prompt_file = prompt_file.with_name(f"{artifact_key}.md")
                        continue
                    with stream:
                        stream.write(full_prompt)
                    break
            output_file = rt_dir / "out" / f"{artifact_key}.json"
            # A CLI can write a different response from the one parsed from stdout.
            provider_output = output_file.with_suffix(".provider.json") if review_call else output_file
            transport_model = active_model
            effort: str | None = None
            if active_provider.type == "http":
                transport_model, _, effort_suffix = active_model.partition("@")
                effort = effort_suffix or None
                # The CLI runner saves the prompt itself; HTTP calls need it saved here.
                if not preserve_artifacts and not review_call:
                    prompt_file.parent.mkdir(parents=True, exist_ok=True)
                    prompt_file.write_text(full_prompt, encoding="utf-8")
            if not review_call:
                self._check_dispatch_pause(run_id)
            # Output left under this key belongs to an earlier call; the new call must not inherit it.
            live_file = rt_dir / "live" / f"{artifact_key}.log"
            try:
                live_file.unlink(missing_ok=True)
            except OSError:
                pass
            writer_base = None
            if reserve_repair:
                # Validate the *actual* prompt, paths and resolved Windows shim
                # before reserving a billable call or claiming a repair round.
                if not allocation.repair_command_ready(
                    active_provider, active_model, workdir, prompt_file, provider_output, full_prompt
                ):
                    prompt_file.unlink(missing_ok=True)
                    return CLIResult("error", 2, "", "Repair command rejected before dispatch", 0, [],
                                     failure_kind="template_error")
                try:
                    reservation = reserve_repair(artifact_key)
                except Exception:
                    prompt_file.unlink(missing_ok=True)
                    raise
                if reservation is None:
                    prompt_file.unlink(missing_ok=True)
                    return None
                metadata = reservation
            elif record_role and not review_call:
                if (artifact_key.startswith("merge_") and "_resolve_" in artifact_key
                        and self.store.repair_contract(run_id) == Contract.V1):
                    metadata = dict(call_id=uuid.uuid4().hex, purpose="merge_conflict", artifact_key=artifact_key,
                                    role=role_name, provider=active_provider.name, model=active_model)
                if (task_id and artifact_key.startswith(f"{task_id}_exec_")
                        and self.store.repair_contract(run_id) == Contract.V1):
                    if not self._task_target_allowed(run_id, task_id, role_name, active_provider, active_model, cfg):
                        return CLIResult("error", 2, "", "Worker outside current execution authority", 0, [],
                                         failure_kind="template_error")
                    cycle = rr.node_cycle(self.store.get_events(run_id, limit=-1), NodeKey(run_id, "task", task_id))
                    try:
                        writer_base = git_ops.writer_snapshot(workdir)
                    except (OSError, GitError) as exc:
                        raise _WriterChanged("unverifiable_worker_input") from exc
                    metadata = dict(call_id=uuid.uuid4().hex, purpose="task_execute", artifact_key=artifact_key,
                                    node_kind="task", target_id=task_id, selection_source="scene" if scene_writer else "lineup",
                                    cycle=cycle,
                                    role=role_name, provider=active_provider.name, model=active_model)
                self.store.log_event(
                    run_id,
                    "role_invoked",
                    actor=f"{role_name}:{active_model}",
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=f"Invoking {role_name} ({active_provider.name}/{active_model})",
                    # Names this call's prompt and output files under the run directory.
                    payload=metadata or {"artifact_key": artifact_key},
                )
            res = await invoke_provider(
                active_provider,
                model=transport_model,
                effort=effort,
                prompt=full_prompt,
                cwd=workdir,
                prompt_file=prompt_file,
                output_file=None if review_call and active_provider.type == "http" else provider_output,
                credentials_path=self.credentials_path,
                cli_executor=None if run_provider_cli is _default_cli_executor else run_provider_cli,
                pricing_settings=cfg.pricing,
                default_stall_timeout=cfg.daemon.default_stall_timeout_sec,
                default_hard_timeout=cfg.daemon.default_hard_timeout_sec,
                extra_env={
                    "VIBEBATON_RUN_ID": run_id,
                    "VIBEBATON_ROLE": role_name,
                    "VIBEBATON_TASK_ID": task_id or "",
                    "VIBEBATON_MILESTONE_ID": milestone_id or "",
                },
                **({"recover_startup_errors": True} if recover_cli_startup_errors else {}),
                **({"review_startup": True} if review_call else {}),
                **({} if active_provider.type == "http" else {"live_file": live_file}),
            )

            def save_reply() -> None:
                # Some CLIs only reply on stdout. Keep the actual reply used by the engine.
                if review_call:
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        reply = res.text
                        reply.encode("utf-8")
                    except UnicodeEncodeError:
                        # Keep the invalid transport string reversible. Validate the original below.
                        reply = json.dumps(reply, ensure_ascii=True)
                    output_file.write_text(reply, encoding="utf-8", newline="")
                elif res.text.strip() and not (output_file.is_file() and output_file.stat().st_size):
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    output_file.write_text(res.text, encoding="utf-8")

            if not review_call:
                if metadata:
                    res = replace(res, call_id=metadata["call_id"], artifact_key=artifact_key)
                    if (reserve_repair or metadata.get("purpose") == "task_execute") and res.failure_kind:
                        metadata["failure_kind"] = res.failure_kind
                if not reserve_repair:
                    save_reply()
            else:
                kind = res.failure_kind or {
                    "error": "http_error" if active_provider.type == "http" else "cli_error",
                    "rate_limited": res.quota_kind or "window_cooldown",
                }.get(res.status, res.status)
                res = replace(res, call_id=metadata["call_id"], artifact_key=artifact_key,
                              failure_kind=kind if res.status != "ok" else "")
                metadata["failure_kind"] = res.failure_kind
            if record_role:
                payload: dict[str, str | int | float] = {
                    **metadata,
                    "role": role_name,
                    "provider": active_provider.name,
                    "model": active_model,
                    "duration_sec": round(float(res.duration_sec), 3),
                    "status": res.status,
                    "exit_code": res.exit_code,
                }
                has_cli_usage = active_provider.type != "http" and any((
                    res.prompt_tokens, res.completion_tokens, res.cached_tokens,
                ))
                if has_cli_usage or res.prompt_tokens > 0:
                    payload["prompt_tokens"] = res.prompt_tokens
                if has_cli_usage or res.completion_tokens > 0:
                    payload["completion_tokens"] = res.completion_tokens
                if has_cli_usage or res.cached_tokens > 0:
                    payload["cached_tokens"] = res.cached_tokens
                if res.cost_usd is not None:
                    payload["cost_usd"] = res.cost_usd
                self.store.log_event(
                    run_id,
                    "role_completed",
                    actor=f"{role_name}:{active_model}",
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=(
                        f"Completed {role_name} ({active_provider.name}/{active_model}) "
                        f"in {float(res.duration_sec):.1f}s ({res.status})"
                    ),
                    payload=payload,
                )
            if writer_base and res.status != "ok":
                try:
                    if res.status in ("timeout", "stalled") or git_ops.writer_snapshot(workdir) != writer_base:
                        raise _WriterChanged("failed_worker_may_have_written")
                except (OSError, GitError) as exc:
                    raise _WriterChanged("unverifiable_worker_output") from exc
            if reserve_repair:
                save_reply()
            if review_call:
                save_reply()
                try:
                    if (resolve_ref_sha(workdir, "HEAD") != req.candidate.candidate_sha
                            or self._review_workspace(workdir, req.candidate.tree_sha) != branch):
                        raise SchemaValidationError("Review candidate changed during dispatch")
                except (GitError, SchemaValidationError):
                    self.store.log_event(run_id, "review_workspace_changed", task_id=task_id,
                                         milestone_id=milestone_id, payload={"call_id": call_id})
                    raise
            if res.status == "ok":
                # The reply is in the artifacts now. A failed call keeps its live output for diagnosis.
                try:
                    live_file.unlink(missing_ok=True)
                except OSError:
                    pass
            return res

    def _task_target_allowed(self, rid: str, task_id: str, role: str, provider: ProviderConfig,
                             model: str, cfg: BatonConfig) -> bool:
        """Guard the actual v1 worker inside its provider slot, including fallbacks."""
        if cfg is not self.cfg:
            return False
        target = rr.RepairTarget.from_spec(role, provider.name, model)
        snapshot = rr.decode_repair_snapshot(self._repair_snapshots(rid)["task:" + task_id])
        auth = snapshot.authorization
        if auth.workspace != str(self.repo_path):
            return False
        events = self.store.get_events(rid, limit=-1)
        node = diagnosis.node_models(events, "task", task_id)
        retry = diagnosis.task_overlay(events, task_id, []).retry_model
        seats = rr._execution_seats(auth)
        pin = _active_pin(seats, events, task_id)
        lock = node.execute_model
        if retry:
            p, _, spec = retry.partition(":")
            if lock or pin or target == rr.RepairTarget.from_spec(role, p, spec):
                lock = retry
        if lock:
            p, _, spec = lock.partition(":")
            if target != rr.RepairTarget.from_spec(role, p, spec):
                return False
            active = (rr.RepairSeat(target, "node"),)
        elif pin:
            if replace(pin.target, role=role) != target:
                return False
            active = (replace(pin, target=target),)
        else:
            active = tuple(s for s in seats if _retained_repair_seat(cfg, s))
            if not any(s.target == target for s in active):
                # Only a confirmed step of the same execution role can be derived.
                if not any(slot.start.role == role and any(o.target == target for o in slot.upgrades)
                           and any(replace(s.target, effort=slot.start.effort) == slot.start for s in active)
                           for slot in snapshot.slots):
                    return False
        route = allocation.build_repair_routing(
            cfg, replace(auth, seats=active), credentials_path=self.credentials_path,
            provider_states=self._repair_provider_states(cfg, active), confirmed=snapshot,
        )
        return route.availability.get(target) == "ready"

    def _repair_provider_states(
        self, cfg: BatonConfig, seats: tuple[rr.RepairSeat, ...],
    ) -> dict[str, allocation.RepairAvailability]:
        statuses: dict[str, allocation.RepairAvailability] = {}
        for provider in {s.target.provider for s in seats if s.target.provider in cfg.providers}:
            required = credentials.PROVIDER_KEY_MAP.get(provider, ())
            keys = credentials.list_present_provider_keys(required, self.credentials_path) if required else ()
            refs = credentials.read_dsh_credential_refs() if provider in credentials.DSH_CREDENTIAL_PROVIDERS else ()
            ready = credentials.provider_keys_ready(provider, keys, refs, cfg.providers[provider].env)
            statuses[provider] = ("unavailable" if not ready or self._provider_is_billing_exhausted(provider) else
                                  "cooldown" if self.store.get_provider_cooldown(provider) > 0 else "ready")
        return statuses

    @staticmethod
    def _repair_domain(task: TaskSpec) -> str:
        return scene_mode.infer_domain(task)[0]

    def preview_repair(
        self, *, task: TaskSpec | None, overrides: dict[str, str],
        scenes: scene_mode.SceneTable | None = None, domain: str = "",
        allow_repair_effort_step_up: bool = False, catalog: list[ModelCapability] | None = None,
    ) -> rr.RepairSnapshot:
        """Read-only launch preview. Legacy allocation only identifies the effective task seat."""
        cfg = self.cfg
        expert = task.escalate_role if task else "critical_executor"
        primary = task.assignee_role if task else expert
        domain = self._repair_domain(task) if task else domain
        seats: list[rr.RepairSeat] = []
        exclusions = []

        def add(name: str, provider: str, model: str, source: rr.SeatSource, purpose: rr.SeatPurpose,
                fallback: bool = False, allocated: bool = False, allocation_source: rr.AllocationSource = "primary") -> None:
            try:
                target = rr.RepairTarget.from_spec(name, provider, model)
            except SchemaValidationError:
                exclusions.append(f"{name}:{source}:invalid_target")
                return
            seats.append(rr.RepairSeat(target, source, purpose, fallback, allocated, allocation_source))

        for name in dict.fromkeys((primary, expert)):
            if name not in cfg.roles:
                continue
            purpose = "execute" if name == primary else "expert"
            scene = scene_mode.scene_for(domain or "backend", name) if task else None
            preferred = scenes[scene]["execute"] if scenes and scene in scenes else ()
            scene_start = len(seats)
            for spec in preferred:
                provider, _, model = spec.partition(":")
                add(name, provider, model, "scene", "core" if name != primary else purpose, len(seats) > scene_start)
            role = cfg.roles[name]
            source = "lineup" if name in overrides else "default"
            provider, model = role.provider, role.model
            allocated = False
            origin = "primary"
            if name in overrides:
                spec = overrides[name].strip()
                if ":" in spec and spec.partition(":")[0] not in cfg.providers:
                    provider, _, model = spec.partition(":")
                elif ":" not in spec and provider not in cfg.providers:
                    model = spec
                else:
                    resolved, _ = cfg.resolve_role(name, overrides)
                    provider, model = resolved.provider, resolved.model
            elif task and name == primary:
                try:
                    provider, model, _, pinned = self._resolve_task_worker_model(
                        task, cfg, catalog if catalog is not None else build_model_catalog(cfg, None), name, {}, None,
                        repair_v1=True,
                    )
                except (ValueError, KeyError):
                    exclusions.append(f"{name}:allocation:unavailable")
                else:
                    if pinned:
                        source = "pinned"
                    allocated = (provider, model) != (role.provider, role.model)
                    if allocated:
                        identity = (provider, rr.canonical_repair_model(provider, model.partition("@")[0]))
                        for index, (channel, spec) in enumerate(allocation._role_targets(role)):
                            if identity == (channel, rr.canonical_repair_model(channel, spec.partition("@")[0])):
                                origin = "fallback" if index else "primary"
                                break
                        else:
                            origin = "plan"
            add(name, provider, model, source, purpose, allocated=allocated, allocation_source=origin)
            for fb in role.fallback:
                if fb.model:
                    add(name, fb.provider, fb.model, "default" if source == "pinned" else source, purpose, True)

        def digest(value: object) -> str:
            return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        def canonical(spec: str) -> str:
            provider, _, model = spec.strip().partition(":")
            if provider == "claude_sub":
                try:
                    return provider + ":" + rr.RepairTarget.from_spec("seat", provider, model).spec
                except SchemaValidationError:
                    pass
            return spec.strip()

        lineup = {name: canonical(spec if ":" in spec or name not in cfg.roles
                                  else cfg.roles[name].provider + ":" + spec)
                  for name, spec in overrides.items()}
        table = {scene: {key: [canonical(v) for v in values] for key, values in slots.items()}
                 for scene, slots in (scenes or {}).items()}
        auth = rr.RepairAuthorization(str(self.repo_path), tuple(seats), allow_repair_effort_step_up, expert,
                                      digest(lineup), digest(table), tuple(exclusions))
        route = allocation.build_repair_routing(
            cfg, auth, credentials_path=self.credentials_path,
            provider_states=self._repair_provider_states(cfg, auth.seats),
            domain=domain, tier=task.tier if task else TaskTier.CRITICAL,
        )
        # A static single-provider preference cannot manufacture an effort
        # missing from the authoritative workspace catalog.
        for i, seat in enumerate(seats):
            if (seat.source == "default" and seat.allocated and seat.allocation_source != "plan"
                    and route.unavailable_reasons.get(seat.target) == "unsupported_spec"):
                role = cfg.roles[seat.target.role]
                for channel, spec in allocation._role_targets(role):
                    if channel != seat.target.provider:
                        continue
                    try:
                        configured = rr.RepairTarget.from_spec(seat.target.role, channel, spec)
                    except SchemaValidationError:
                        continue
                    if configured.model == seat.target.model:
                        seats[i] = replace(seat, target=configured, allocated=False)
                        break
        if tuple(seats) != auth.seats:
            auth = replace(auth, seats=tuple(seats))
            route = allocation.build_repair_routing(
                cfg, auth, credentials_path=self.credentials_path,
                provider_states=self._repair_provider_states(cfg, auth.seats),
                domain=domain, tier=task.tier if task else TaskTier.CRITICAL)
        if any(s.source == "pinned" for s in seats):
            # Only an executable scene can supersede a pin. Preserve the pin
            # as a lock if the actual first writer falls back to it.
            usable = any(s.source == "scene" and s.purpose == "execute"
                         and s.target in route.availability for s in seats)
            if usable:
                seats = [replace(s, source="default", shadowed_pin=True) if s.source == "pinned" else s
                         for s in seats]
            else:
                seats = [s for s in seats if s.source != "scene" or s.purpose != "execute"]
            route = replace(route, authorization=replace(auth, seats=tuple(seats)))
        return rr.preview_repair(route, milestone=task is None)

    def _repair_snapshots(self, run_id: str, catalog: list[ModelCapability] | None = None) -> dict[str, Any]:
        """Freeze before execution, including other nodes that might start after a reload."""
        for event in self.store.get_events(run_id, limit=-1):
            if event["kind"] == "repair_authorization":
                return json.loads(event["payload_json"])
        run = self.store.get_run(run_id)
        overrides = json.loads(run["model_overrides_json"] or "{}")
        table = self._run_scene_table(run_id)
        allow, shown = self._launch_repair_authorization(run_id)
        plans = {}
        def confirmed(key: str, domain: str) -> str:
            # Each node is held to the plan of its own domain; snapshots without one fall back to the bare key.
            return key + ":" + domain if shown is not None and key + ":" + domain in shown else key

        for row in self.store.get_tasks(run_id):
            task = TaskSpec.from_dict(json.loads(row["spec_json"]))
            plans["task:" + task.id] = asdict(_within_launch(self.preview_repair(
                task=task, overrides=overrides, scenes=table, catalog=catalog, allow_repair_effort_step_up=allow,
            ), shown, confirmed("task:" + task.assignee_role, self._repair_domain(task))))
        for domain in ("", *scene_mode.DOMAINS):
            plans["milestone:" + domain] = asdict(_within_launch(self.preview_repair(
                task=None, overrides=overrides, scenes=table, domain=domain, allow_repair_effort_step_up=allow,
            ), shown, "milestone:" + domain if shown is not None and "milestone:" + domain in shown else "milestone:"))
        return self.store.freeze_repair_authorization(run_id, plans)

    def _launch_repair_authorization(self, run_id: str) -> tuple[bool, dict[str, rr.RepairSnapshot] | None]:
        """The step-up switch and the targets the launch confirmed, from this run's own creation record.

        CLI, MCP, older clients and revisions have no confirmation: the switch stays off and the
        freeze uses the configuration in force now. A confirmed launch can only narrow from here.
        """
        selection = self._guided_launch_selection(run_id)
        confirmed = selection.get("repair_snapshot")
        if not isinstance(confirmed, dict):
            return False, None
        try:
            if confirmed["workspace"]["path"] != str(self.repo_path):
                return False, {}
            shown = {key: rr.decode_repair_snapshot(plan) for key, plan in confirmed["plans"].items()}
        except (AttributeError, KeyError, TypeError, SchemaValidationError):
            return False, {}  # an unreadable confirmation authorizes no repair path
        allow = (selection.get("allow_repair_effort_step_up") is True
                 and confirmed.get("allow_repair_effort_step_up") is True)
        return allow, shown

    def _check_repair_control(self, run_id: str) -> None:
        self._check_dispatch_pause(run_id)
        if self.store.get_run(run_id)["status"] not in (RunStatus.PENDING, RunStatus.PLANNING, RunStatus.RUNNING):
            raise RunLimitPause()

    def _repair_plan(self, node: NodeKey) -> TaskSpec | MilestoneSpec:
        if (self.store.repair_contract(node.run_id) != Contract.V1
                or Path(self.store.get_run(node.run_id)["repo_path"]).resolve() != self.repo_path):
            raise SchemaValidationError("Wrong repair contract or workspace")
        if node.node_kind == "task":
            return TaskSpec.from_dict(json.loads(self.store.get_task(node.run_id, node.target_id)["spec_json"]))
        plan = next(m for m in self.store.get_milestones(node.run_id) if m["id"] == node.target_id)
        tasks = [TaskSpec.from_dict(json.loads(t["spec_json"]))
                 for t in self.store.get_tasks(node.run_id, node.target_id)]
        return MilestoneSpec(node.target_id, plan["title"], gate_commands=json.loads(plan["gate_commands_json"]),
                             tasks=tasks)

    def repair_scope(
        self, state: rr.NodeState, workdir: Path, *, grants: tuple[rr.ExactGrant, ...] = (),
        operations: Mapping[str, rr.RepairOperation] | None = None,
    ) -> rr.RepairScope | rr.ScopeRequest:
        """Only the host supplies approved grants. Operations never add paths to a finding."""
        node = state.node
        spec = self._repair_plan(node)
        events = self.store.get_events(node.run_id, limit=-1)
        milestone = isinstance(spec, MilestoneSpec)
        patterns, fallback = [], []
        before = state.candidate
        delivered = set(git_ops.delivery_paths(workdir, before))
        for task in spec.tasks if milestone else [spec]:
            paths = diagnosis.task_overlay(events, task.id, task.allowed_paths).allowed_paths
            patterns.extend(paths)
            if not paths:
                child = self.store.get_repair_state(NodeKey(node.run_id, "task", task.id)) if milestone else state
                eligible = delivered
                if child:
                    # No grant can expand a later scope. Intersect the initial
                    # task contribution, its final delta, and the parent delta.
                    initial = child.rounds[0].input_candidate if child.rounds else child.candidate
                    eligible = eligible.intersection(git_ops.delivery_paths(workdir, initial))
                    if initial != child.candidate:
                        eligible.intersection_update(git_ops.delivery_paths(workdir, child.candidate))
                    if not milestone or not eligible:
                        fallback.extend(sorted(eligible))
                        continue
                deliveries = [e for e in events if e["kind"] == "task_passed" and e["milestone_id"] == spec.id]
                record = next((e for e in reversed(deliveries) if e["task_id"] == task.id), None)
                receipt = evidence._payload(record) if record else {}
                sha = receipt.get("commit_sha")
                if not sha and child:
                    fallback.extend(sorted(eligible))
                elif not sha and len(spec.tasks) == 1:
                    initial = state.rounds[0].input_candidate if state.rounds else before
                    fallback.extend(p for p in git_ops.delivery_paths(workdir, initial) if p in delivered)
                elif sha and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha) and sha != before.base_sha:
                    # Old receipts have only a tip. An earlier task at the same
                    # tip already owns that squash, so this delivery was empty.
                    if (receipt.get("merge_base_sha") == sha or any(
                            e["id"] < record["id"] and evidence._payload(e).get("commit_sha") == sha
                            for e in deliveries)):
                        continue
                    _run_git(workdir, ["merge-base", "--is-ancestor", before.base_sha, sha])
                    _run_git(workdir, ["merge-base", "--is-ancestor", sha, before.candidate_sha])
                    history = git_ops._run_git(workdir, ["rev-list", "--parents", "-n", "1", sha, "--"])
                    commits = history.stdout.split()
                    if len(commits) != 2 or commits[0] != sha:
                        raise SchemaValidationError("Expected a single-parent squash delivery")
                    parent = commits[1]
                    if receipt.get("merge_base_sha", parent) != parent:
                        raise SchemaValidationError("Delivery parent differs from registered integration")
                    changed = git_ops._git_paths(workdir, ["diff", "--no-renames", "--name-only", "-z",
                                                           parent, sha, "--"])
                    fallback.extend(p for p in changed if p in eligible)
        shared, copies = git_ops.effective_worktree_presets(self.cfg.worktree)
        outer = rr.OuterScope(tuple(patterns), tuple(dict.fromkeys(fallback)),
                              tuple(g for g in grants if g.node == node and g.cycle == state.cycle),
                              tuple(shared + copies))
        baseline = rr.RepairBaseline(before, len(state.rounds) + 1)
        tracked = set(git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", before.tree_sha]))
        entries = []
        approved = {(g.issue_id, g.path): g.operation for g in outer.grants}
        for issue in state.unresolved:
            finding = issue.finding
            if finding.tier != "blocking":
                raise SchemaValidationError("Unexpected nonblocking repair")
            related = (rr.RelatedPath(finding.file, finding.message), *finding.related_paths)
            renamed = {p.path for p in related if approved.get((issue.id, p.path)) == "rename"}
            for path in related:
                default = "modify" if path.path in tracked else "create"
                prior = approved.get((issue.id, path.path))
                if prior == "rename" and (len(renamed & tracked) != 1 or len(renamed - tracked) != 1):
                    prior = None
                if prior == "delete" and path.path not in tracked or prior in ("modify", "create") and prior != default:
                    prior = None
                op = (operations or {}).get(path.path, prior or default)
                entries.append(rr.RepairPath(issue.id, path.path, op, path.reason))
        git_ops._guard_repair_paths(workdir, (p.path for p in entries), before.tree_sha)
        missing = tuple(p for p in entries if not outer.permits(before, p.path, p.operation, p.issue_id))
        if missing:
            # A rename must survive approval as a pair even when one end is in the original scope.
            renames = {p.issue_id for p in missing if p.operation == "rename"}
            if renames:
                missing = tuple(p for p in entries if p in missing or p.operation == "rename" and p.issue_id in renames)
            # A grant cannot make a protected path or malformed operation safe.
            proposed = tuple(rr.ExactGrant(node, state.cycle, p.path, p.operation, p.issue_id) for p in missing)
            rr.RepairScope(baseline, replace(outer, grants=outer.grants + proposed),
                           tuple(i.id for i in state.unresolved), tuple(entries))
            return rr.ScopeRequest(baseline, missing)
        scope = rr.RepairScope(baseline, outer, tuple(i.id for i in state.unresolved), tuple(entries))
        git_ops.validate_repair_paths(workdir, scope)
        return scope

    async def validate_candidate(
        self, candidate: rr.Candidate, workdir: Path, *, require_receipts: bool = False,
    ) -> evidence.GateEvidence:
        """M5 entry for sealed normal and conflict commits. Never advance a target ref."""
        node = candidate.node
        spec = self._repair_plan(node)
        milestone = isinstance(spec, MilestoneSpec)
        commands = spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else []
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(node.run_id, node.target_id)["milestone_id"]
        validation = rr.ValidationRound(candidate, uuid.uuid4().hex, tuple(commands))
        if git_ops.repair_checkout(workdir)[0] != git_ops.repair_checkout(self.repo_path)[0]:
            raise GitError("Wrong candidate repository")
        attachment = git_ops.check_sealed_candidate(workdir, candidate)
        if commands:
            timeout = max(self.cfg.policies.gate_timeout_sec,
                          diagnosis.extended_gate_timeout(self.store.get_events(node.run_id, limit=-1)) or 0)
            isolated = self._worktree_root() / ("gate-" + validation.gate_suite_id)
            owner = f"pid:{os.getpid()}:{_get_process_creation_marker(os.getpid())}:{validation.gate_suite_id}"
            gate_owner = dict(candidate=asdict(candidate), gate_suite_id=validation.gate_suite_id, execution_owner=owner)
            git_ops.create_worktree(self.repo_path, isolated, None, candidate.candidate_sha)
            try:
                git_ops.apply_worktree_presets(self.repo_path, isolated, self.cfg.worktree)

                def check() -> None:
                    if (git_ops.check_sealed_candidate(isolated, candidate) != "HEAD"
                            or git_ops.check_sealed_candidate(workdir, candidate) != attachment):
                        raise GitError("Gate checkout or source branch changed")

                def start(index: int, total: int, command: str) -> Path:
                    # record_gate_started checks both sealed trees before writing the start event.
                    if (_run_git(isolated, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip() != "HEAD"
                            or _run_git(workdir, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip() != attachment):
                        raise GitError("Gate checkout or source branch changed")
                    key = evidence.record_gate_started(self.store, validation, index, total, command,
                                                       workdir=isolated, timeout_sec=timeout, milestone_id=mid,
                                                       source=workdir, owner=owner)
                    # A start notice precedes dispatch. After this claim, require the
                    # process completion record before recovering an abandoned checkout.
                    self.store.log_event(node.run_id, "gate_command_claimed", task_id=task_id, milestone_id=mid,
                                         payload=dict(gate_owner, index=index))
                    return self._runtime_dir(node.run_id) / "gates" / (key + ".log")

                suite = await run_gate_suite(commands, workdir=isolated, timeout_sec=timeout,
                                             on_command_start=start, capture_command_errors=True)
                check()
                self.store.log_event(node.run_id, "gate_commands_finished", task_id=task_id, milestone_id=mid,
                                     payload=dict(gate_owner, passed=bool(suite.passed and len(suite.results) == len(commands)
                                         and all(evidence.receipt_payload(node.node_kind, node.target_id, r)["passed"]
                                                 for r in suite.results))))
                record_gate_receipts(self.store, node.run_id, node.node_kind, node.target_id, suite.results,
                                     milestone_id=mid, validation=validation, workdir=isolated)
                results = [replace(r, passed=False) if not evidence.receipt_payload(
                    node.node_kind, node.target_id, r)["passed"] else r for r in suite.results]
                if not suite.passed or any(not r.passed for r in results):
                    raise RepairGateFailed(GateSuiteResult(False, results))
            finally:
                git_ops.remove_worktree(self.repo_path, isolated, allow_detached=True, force=True,
                                        worktree_settings=self.cfg.worktree)
        if git_ops.check_sealed_candidate(workdir, candidate) != attachment:
            raise GitError("Source branch changed")
        return evidence.index_gate_suite(validation, self.store.get_events(node.run_id, limit=-1),
                                         workdir=workdir, require_receipts=require_receipts)

    @staticmethod
    def _repair_review_data(
        state: rr.NodeState, delta: rr.DeltaManifest, receipt: rr.RepairReceipt,
        gates: evidence.GateEvidence, workdir: Path, children: tuple[rr.NodeState, ...],
    ) -> tuple[rr.CandidateEvidence, dict[str, str]]:
        current = delta.candidate
        delivery = git_ops.delivery_paths(workdir, current)
        paths = set(delivery)
        for issue in rr._issue_index(state, children).values():
            paths.add(issue.finding.file)
            paths.update(p.path for p in issue.finding.related_paths)
        tracked = set(git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", current.tree_sha]))
        sources = {p: git_ops.repair_source(workdir, current.tree_sha, p)
                   for p in paths & tracked if p not in {f.path for f in delta.files}}
        material, artifacts = rr.repair_artifacts(state, delta, receipt, gates.suite, gates.refs,
                                                 candidate_files=sources, delivery=delivery)
        return material, artifacts

    def _repair_review_notes(
        self, origin: rr.NodeState, children: tuple[rr.NodeState, ...], events: list[dict[str, Any]],
        current: rr.Candidate,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        node = origin.node
        milestone = node.node_kind == "milestone"
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(node.run_id, task_id)["milestone_id"]
        limitations = tuple(dict.fromkeys(f.message for s in (origin, *children) for a in s.reviews
                                          for f in a.review.blocking_issues if f.tier == "known_limitation"))
        approvals = tuple(p["note"] for e in events if e["kind"] == "human_decision"
                          and e["task_id"] == task_id and e["milestone_id"] == mid
                          and (p := evidence._payload(e)).get("decision") == "approve"
                          and p.get("decision_kind") == ("milestone_amendment" if milestone else "task_scope_amendment")
                          and p.get("candidate_sha") == current.candidate_sha and p.get("note"))
        return approvals, limitations

    async def run_scoped_repair(
        self, node: NodeKey, workdir: Path, *, max_chars: int,
        grants: tuple[rr.ExactGrant, ...] = (), operations: Mapping[str, rr.RepairOperation] | None = None,
        regression: rr.RegressionProof | None = None,
        integration: tuple[str, str] | None = None,
        _resumed_heal: tuple[rr.Candidate, tuple[rr.RepairAttempt, ...], str] | None = None,
    ) -> evidence.ReviewSample | rr.ScopeRequest:
        """Execute one v1 rejection through mechanical validation. M5 owns review dispatch and merge."""
        rid = node.run_id
        origin = self.store.get_repair_state(node)
        if not origin or not rr.repair_trigger(origin) or not origin.unresolved:
            raise RepairStopped("no_pending_rejection")
        # Human-confirmed exact paths for this node and cycle, re-verified from the stored request.
        grants = tuple(dict.fromkeys((*grants, *self.store.repair_grants(node))))
        spec = self._repair_plan(node)
        milestone = isinstance(spec, MilestoneSpec)
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(rid, task_id)["milestone_id"]
        current = origin.candidate
        if _resumed_heal:
            item = rr.registered_dispatch(origin)
            current, prior_attempts, failure = _resumed_heal
            if (not milestone or not integration or not item or not item.issue_ids or not prior_attempts
                    or current.node != node or current.cycle != origin.cycle or not failure):
                raise RepairStopped("unconfirmed_gate_heal")
            # Recreate the original scope and routing input. The persisted state still
            # holds the first charge and will reserve only the missing mechanical attempt.
            origin = replace(origin, rounds=origin.rounds[:-1], repairs_used=origin.repairs_used - 1)
        try:
            git_ops.require_repair_worktree(self.repo_path, workdir)
        except (GitError, OSError, ValueError) as exc:
            raise RepairStopped("repair_requires_isolated_checkout") from exc
        attachment = git_ops.check_sealed_candidate(workdir, current)
        if task_id:
            registered = self.store.get_task(rid, task_id)
            if ((registered["worktree_path"] and Path(registered["worktree_path"]).resolve() != workdir.resolve())
                    or (registered["branch_name"] and attachment != "refs/heads/" + registered["branch_name"])):
                raise RepairStopped("wrong_repair_worktree")
        scope = self.repair_scope(origin, workdir, grants=grants, operations=operations)

        def report(result: str, **fields: Any) -> dict[str, Any]:
            operation = uuid.uuid4().hex
            details = {k: fields.pop(k) for k in ("receipt", "missing", "reason") if k in fields}
            if details:
                directory = self._runtime_dir(rid) / "repair"
                directory.mkdir(exist_ok=True)
                if directory.resolve().parent != self._runtime_dir(rid).resolve():
                    raise SchemaValidationError("Unsafe repair evidence directory")
                key = fields.setdefault("evidence_key", "repair/" + operation)
                data = json.dumps(details, ensure_ascii=False).encode()
                with (directory / (key.split("/")[1] + ".json")).open("xb") as stream:
                    stream.write(data)
                fields["details_digest"] = hashlib.sha256(data).hexdigest()
            return dict(node_kind=node.node_kind, target_id=node.target_id, baseline=asdict(scope.baseline),
                        candidate=asdict(current), cycle=origin.cycle, operation_id=operation,
                        issue_ids=[i.id for i in origin.unresolved],
                        repairs_used=self.store.get_repair_state(node).repairs_used, result=result, **fields)

        def log(result: str, *, terminal: bool = False, **fields: Any) -> None:
            checked = report(result, **fields)
            if terminal and self.store.finish_failed_repair(self.store.get_repair_state(node), mid, checked):
                return
            self.store.log_event(rid, "repair_scope_checked", task_id=task_id, milestone_id=mid, payload=checked)

        if isinstance(scope, rr.ScopeRequest):
            log("authorization_required", file_count=len(scope.missing), missing=[asdict(p) for p in scope.missing])
            return scope
        events = self.store.get_events(rid, limit=-1)
        hashes = {evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
        if len(hashes) != 1 or not all(hashes):
            raise SchemaValidationError("Missing or inconsistent repair snapshot")
        digest = hashes.pop()
        recorded = self.store.get_run(rid).get("rfc_snapshot_path")
        text = evidence.read_repair_rfc(self._runtime_dir(rid), digest, recorded)
        sections, clauses = evidence._repair_sections(text)
        specs = spec.tasks if milestone else [spec]
        criteria = evidence.repair_criteria(digest, sections, clauses, specs)
        children = tuple(child for t in spec.tasks if
                         (child := self.store.get_repair_state(NodeKey(rid, "task", t.id)))) if milestone else ()
        goal = "\n".join([spec.title, *(f"{t.id} {t.title}\n{t.description}" for t in specs)])
        bindings = tuple(CriterionBinding(f"AC-{i}", i, text, item["gate_commands"], item["source"], True)
                         for (i, text), item in evidence._confirmed_bindings(events).items())
        approvals, limitations = self._repair_review_notes(origin, children, events, current)
        commands = tuple(spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else [])
        template = self._load_prompt_template(RoleConfig("repair", "", "", "prompts/repair_v1_worker.md")).strip()
        if not template:
            raise RepairStopped("missing_repair_template")
        limit = (origin.repair_limit if milestone else spec.max_self_heal if spec.max_self_heal is not None
                 else self.cfg.policies.max_self_heal_attempts)
        gate_result = json.dumps([evidence._payload(e) for e in events if e["kind"] == "gate_receipt"
                                  and origin.gate_suite and evidence._payload(e).get("gate_suite_id")
                                  == origin.gate_suite.gate_suite_id], ensure_ascii=False)
        attempts = ()
        if _resumed_heal:
            attempts, gate_result = prior_attempts, failure
        try:
            while True:
                state = self.store.get_repair_state(node)
                data = rr.repair_worker_input(state, scope, tuple(criteria.values()), goal=goal,
                                              gate_result=gate_result, children=children, bindings=bindings,
                                              approvals=approvals, known_limitations=limitations, commands=commands,
                                              acceptance_sections=tuple(sections["acceptance"]))
                prompt = json.dumps(data, ensure_ascii=False)
                if len(template) + len(prompt) + 7 > max_chars:
                    raise evidence.MaterialTooLarge("Repair prompt requires manual split")

                def unchanged() -> bool:
                    return (git_ops.check_sealed_candidate(workdir, current) == attachment
                            and self.repair_scope(origin, workdir, grants=grants, operations=operations) == scope)

                result, _ = await self.invoke_repair(
                    node, prompt=prompt, workdir=workdir, artifact_key="repair_" + uuid.uuid4().hex,
                    allowed_files=scope.allowed_files, unchanged=unchanged, regression=regression,
                    _origin=origin, _template=template, _offset=len(attempts), _heal_limit=limit)
                state = self.store.get_repair_state(node)
                item = state.rounds[-1]
                events = self.store.get_events(rid, limit=-1)
                calls = [evidence._payload(e) for e in events if e["kind"] == "role_invoked"]
                attempts = tuple(rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                                 for p in calls if p.get("purpose") == node.node_kind + "_repair"
                                 and p.get("target_id") == node.target_id and p.get("cycle") == origin.cycle
                                 and p.get("round") == item.round and p.get("candidate_id") == origin.candidate.candidate_id)
                if (not attempts or result.invalid_utf8 or result.output_truncated or result.exit_code != 0
                        or _run_git(workdir, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip() != attachment):
                    raise RepairStopped("untrusted_repair_output")
                receipt = rr.validate_repair_receipt(result.text, scope)
                if any(row.action == "blocked" for row in receipt.repairs):
                    log("blocked", terminal=True, receipt=asdict(receipt))
                    raise RepairStopped("blocked")
                _run_git(workdir, ["merge-base", "--is-ancestor", current.candidate_sha, "HEAD"])
                delta = git_ops.commit_repair_changes(workdir, "Repair " + node.target_id, scope, receipt,
                                                      candidate_id=uuid.uuid4().hex)
                if delta.candidate.tree_sha == current.tree_sha:
                    raise RepairStopped("no_effective_increment")
                if integration:
                    # Seal the worker's receipt before the internal Git transaction. A crash
                    # after its CAS must not authorize another writer for this same round.
                    log("integration_ready", receipt=asdict(receipt), source_sha=delta.candidate.candidate_sha,
                        source_tree=delta.candidate.tree_sha, attempts=[asdict(a) for a in attempts])
                    staged = replace(item, attempts=attempts, output_candidate=delta.candidate,
                                     receipt_key="repair/" + delta.candidate.candidate_id,
                                     changed_paths=tuple(p for f in delta.files for p in f.paths))
                    state, integrated = await self._integrate_milestone(
                        state, workdir, *integration, current.candidate_sha, delta.candidate, staged)
                    delta = replace(delta, candidate=integrated)
                    if git_ops.collect_repair_delta(workdir, scope.baseline, integrated) != delta:
                        raise RepairStopped("changed_integration")
                current = delta.candidate
                try:
                    gates = await self.validate_candidate(current, workdir, require_receipts=bool(
                        milestone and self.store.open_scope_deferrals(rid, mid)))
                except RepairGateFailed as exc:
                    charge = next(p for p in reversed(calls) if p.get("artifact_key") in
                                  {a.artifact_key for a in attempts} and (p["attempt"] == 1 or p.get("self_heal")))
                    used = state.repairs_used if milestone else self.store.get_task(rid, task_id)["self_heal_count"]
                    log("gate_failed", terminal=not exc.suite.environment_error and used >= limit,
                        receipt=asdict(receipt), charge_id=charge["call_id"],
                        environment_error=bool(exc.suite.environment_error))
                    if milestone and exc.suite.environment_error:
                        if charge.get("self_heal"):
                            if not self.store.void_repair_heal(state, charge["call_id"], "gate_environment"):
                                raise RepairStopped("stale_heal_charge") from exc
                        else:
                            self.store.commit_repair(
                                node, replace(item, billing_status="voided", void_reason="gate_environment"),
                                expected_revision=state.revision, request_id=item.trigger_review_id,
                                operation_id="void-" + charge["call_id"])
                    if exc.suite.environment_error or used >= limit:
                        raise
                    gate_result = str(exc)
                    continue
                if (not unchanged() or git_ops.collect_repair_delta(workdir, scope.baseline, current) != delta):
                    raise RepairStopped("changed_candidate")
                material, artifacts = self._repair_review_data(state, delta, receipt, gates, workdir, children)
                selection = select_required_issues(state, material, {}, children)
                request = ReviewRequest(uuid.uuid4().hex, current, node.node_kind, selection.required_issue_ids,
                                        material.refs, selection.reused, no_commands=not commands)
                sample = evidence.ReviewSample(request, spec, digest, material, artifacts, max_chars, recorded=recorded,
                                               workdir=workdir, bindings=bindings, approvals=approvals,
                                               known_limitations=limitations)
                sample.indexed_artifacts(self.store.get_events(rid, limit=-1))
                key = "repair/" + current.candidate_id
                completed = replace(item, attempts=attempts, output_candidate=current, receipt_key=key,
                                    changed_paths=tuple(p for f in delta.files for p in f.paths))
                checked = report("pending_review", receipt=asdict(receipt), evidence_key=key,
                                 evidence_digest=evidence.evidence_digest(material), file_count=len(delta.files),
                                 block_count=sum(len(f.blocks) for f in delta.files))
                self._seal_repair(state, completed, checked, mid)
                return sample
        except (SchemaValidationError, GitError, RepairStopped) as exc:
            if str(exc) != "blocked" and not isinstance(exc, RepairGateFailed):
                log("rejected", terminal=True, violation=type(exc).__name__, reason=str(exc))
            raise

    def _seal_repair(self, state: rr.NodeState, completed: rr.RepairRound, checked: dict, mid: str) -> rr.NodeState:
        node = state.node
        git_ops.seal_candidate_ref(self.repo_path, completed.output_candidate)
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sealed = self.store.commit_repair(
                node, completed, operation_id=completed.receipt_key, expected_revision=state.revision,
                request_id=completed.trigger_review_id, _conn=conn)
            if not sealed:
                raise RepairStopped("stale_repair")
            self.store._log_event_in_conn(conn, node.run_id, "repair_scope_checked", milestone_id=mid,
                                          task_id=node.target_id if node.node_kind == "task" else None,
                                          payload=checked)
        return sealed

    def _stop_repair_budget(self, state: rr.NodeState, task_id: str | None, milestone_id: str) -> None:
        node = state.node
        self.store.log_event(node.run_id, "repair_stopped", task_id=task_id, milestone_id=milestone_id,
                             payload=dict(reason="budget_exhausted", cycle=state.cycle, target_id=node.target_id,
                                          node_kind=node.node_kind, repairs_used=state.repairs_used,
                                          repair_limit=state.repair_limit, valid_rejects=state.valid_rejects,
                                          unresolved=[i.id for i in state.unresolved]))
        raise RepairStopped("budget_exhausted")

    async def invoke_repair(
        self, node: NodeKey, *, prompt: str, workdir: Path, artifact_key: str, allowed_files: tuple[str, ...],
        regression: rr.RegressionProof | None = None, unchanged: Callable[[], bool] | None = None,
        _origin: rr.NodeState | None = None, _template: str = "", _offset: int = 0, _heal_limit: int = 0,
    ) -> tuple[CLIResult, str]:
        """Dispatch a pending v1 rejection. The caller seals the round after checking the output.

        unchanged must prove the original candidate and workspace still match before a second call.
        """
        if self.store.repair_contract(node.run_id) != Contract.V1:
            raise SchemaValidationError("Repair dispatch requires repair_contract=1")
        state = self.store.get_repair_state(node)
        if not state or Path(self.store.get_run(node.run_id)["repo_path"]).resolve() != self.repo_path:
            raise SchemaValidationError("Invalid repair node or workspace")
        if not workdir.is_dir():
            raise NotADirectoryError(workdir)
        task_id = None
        milestone_id = node.target_id
        if node.node_kind == "task":
            row = self.store.get_task(node.run_id, node.target_id)
            spec = TaskSpec.from_dict(json.loads(row["spec_json"]))
            domain, tier = self._repair_domain(spec), spec.tier
            task_id, milestone_id = node.target_id, row["milestone_id"]
        else:
            domains = {scene_mode.classify_path(i.finding.file) if i.finding.file else "" for i in state.unresolved}
            domain, tier = (domains.pop() if len(domains) == 1 else ""), TaskTier.CRITICAL
        artifact_key = re.sub(r"[^a-zA-Z0-9_-]", "_", artifact_key)[:48] or "repair"
        self._check_repair_control(node.run_id)
        limits = compute_run_limit_state(self.store.get_events(node.run_id, limit=-1))
        if limits["reached"] is not None:
            await self._pause_for_limit(node.run_id, limits, role_name=spec.assignee_role if task_id else "critical_executor",
                                        task_id=task_id, milestone_id=milestone_id)
            raise RunLimitPause()
        if not allowed_files:
            raise RepairStopped("empty_scope")
        if _offset and (not _origin or not state.rounds or state.pending != _origin.pending
                        or state.rounds[-1].input_candidate != _origin.candidate
                        or state.rounds[-1].output_candidate or state.rounds[-1].billing_status != "charged"
                        or state.rounds[-1].allowed_files != allowed_files):
            raise RepairStopped("stale_self_heal")
        if _origin and not _offset and state != _origin:
            raise RepairStopped("stale_repair")
        if state.repairs_used >= state.repair_limit and not (_offset and task_id):
            self._stop_repair_budget(state, task_id, milestone_id)
        plans = self._repair_snapshots(node.run_id)
        snapshot = rr.decode_repair_snapshot(plans[node.node_kind + ":" + (task_id or domain)])
        call = _RepairCall(_origin or state, snapshot, domain, tier, allowed_files, regression, unchanged,
                           _template, state if _offset else None, _heal_limit, _offset)
        return await self._invoke_role(
            node.run_id, snapshot.authorization.escalate_role, prompt, workdir, artifact_key, {},
            task_id=task_id, milestone_id=milestone_id, repair_call=call,
        )

    def _repair_route(
        self, call: _RepairCall, events: list[dict[str, Any]], failed: set[rr.RepairTarget],
    ) -> rr.RepairRouting:
        state = call.state
        node = state.node
        milestone = node.node_kind == "milestone"
        frozen = call.snapshot
        auth = frozen.authorization
        primary = rr._primary_seat(auth, milestone)
        name = primary.target.role if primary else auth.escalate_role
        models = diagnosis.node_models(events, node.node_kind, node.target_id)
        manual = models.fix_model if milestone else models.execute_model
        retry = (diagnosis.milestone_retry_model(events, node.target_id) if milestone else
                 diagnosis.task_overlay(events, node.target_id, []).retry_model)
        # An explicit choice authorizes that exact target only, never a new automatic ladder.
        choices = []
        for source, spec in (("retry", retry), ("node", manual)):
            if spec:
                provider, _, model = spec.partition(":")
                try:
                    choices.append(rr.RepairSeat(rr.RepairTarget.from_spec(name, provider, model), source))
                except SchemaValidationError:
                    return rr.RepairRouting(auth, (), {}, control="permission", confirmed=frozen)
        if choices:
            auth = replace(auth, seats=(*choices, *auth.seats))
            slots = list(frozen.slots)
            for seat in choices:
                if not any(s.start == seat.target for s in slots):
                    slots.append(rr.RepairSlot(seat.target, (), (), (), seat.target.effort))
            frozen = replace(frozen, authorization=auth, slots=tuple(slots))
            if choices[0] not in rr._execution_seats(auth):
                # A non-executable override must not silently unlock the default.
                return rr.RepairRouting(auth, (), {}, control="permission", confirmed=frozen)

        writer = None
        tried = []
        voided = self._voided_heal_calls(events, node)
        completed = {(r.round, r.input_candidate.candidate_id) for r in state.current_rounds
                     if r.billing_status == "charged" and r.output_candidate}
        for event in events:
            if event["kind"] != "role_completed" or event["task_id" if not milestone else "milestone_id"] != node.target_id:
                continue
            data = json.loads(event["payload_json"])
            if data.get("purpose") == "task_execute" and not milestone:
                if data.get("cycle", 0) != state.cycle:
                    continue
            elif (call.active and data.get("purpose") == node.node_kind + "_repair"
                  and data.get("cycle") == state.cycle and data.get("round") == call.active.rounds[-1].round
                  and data.get("candidate_id") == state.candidate.candidate_id
                  and data.get("attempt", 0) <= call.offset):
                if data.get("call_id") in voided:
                    continue
                if data["status"] != "ok":
                    failed.add(rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"]))
                    continue
            elif (data.get("purpose") != node.node_kind + "_repair" or data.get("cycle") != state.cycle
                  or (data.get("round"), data.get("candidate_id")) not in completed):
                continue
            if data.get("failure_kind") in _REPAIR_NOT_STARTED or data["status"] in ("auth_failed", "rate_limited"):
                continue
            target = rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"])
            tried.append(target)
            if data["status"] == "ok":
                writer = target

        if retry and not milestone and any(seat.shadowed_pin for seat in auth.seats):
            pin = _active_pin(auth.seats, events, node.target_id)
            auth = replace(auth, seats=tuple(
                replace(seat, shadowed_pin=False) if seat.shadowed_pin and seat != pin else seat
                for seat in auth.seats))
            frozen = replace(frozen, authorization=auth)
        cfg = self.cfg
        statuses = self._repair_provider_states(cfg, auth.seats)

        active = replace(auth, seats=tuple(s for s in auth.seats if _retained_repair_seat(cfg, s)))
        route = allocation.build_repair_routing(
            cfg, active, credentials_path=self.credentials_path, provider_states=statuses,
            domain=call.domain, tier=call.tier, writer=writer, tried=tuple(tried), confirmed=frozen,
        )
        available = {t: "unavailable" if t in failed else status for t, status in route.availability.items()}
        receipts = []
        if call.regression:
            for event in events:
                if event[node.node_kind + "_id"] != node.target_id:
                    continue
                if event["kind"] == "review_issues_updated":
                    accepted = json.loads(event["payload_json"])
                    if (accepted.get("node_kind") == node.node_kind and accepted.get("cycle") == state.cycle
                            and accepted.get("review_id") == call.regression.review_id):
                        break
                elif event["kind"] == "gate_receipt":
                    receipts.append(json.loads(event["payload_json"]))
        route = replace(route, authorization=auth, availability=available, regression=call.regression,
                        receipts=tuple(receipts))
        if retry and not rr._locked(choices[0], auth.seats, milestone):
            # A new retry origin may reach confirmed expert seats, never a new automatic rung.
            start = choices[0].target
            live = rr.preview_repair(route)
            current = next(s for s in live.slots if s.start == start)
            confirmed = {s.start for s in call.snapshot.slots if s.verified_capability and not s.unavailable_reason}
            experts = tuple(o for o in current.takeovers if o.target in confirmed)
            slots = tuple(replace(s, takeovers=experts,
                                  upgrades=tuple(dict.fromkeys((*s.upgrades, *experts))))
                          if s.start == start else s for s in frozen.slots)
            route = replace(route, confirmed=replace(frozen, slots=slots))
        return route

    @staticmethod
    def _voided_heal_calls(events: list[dict], node: NodeKey) -> set[str]:
        return {call_id for e in events if e["kind"] == "repair_heal_voided"
                and (p := evidence._payload(e)).get("target_id") == node.target_id and p.get("node_kind") == node.node_kind
                for call_id in p.get("call_ids", [p["call_id"]])}

    async def _invoke_repair_targets(
        self, call: _RepairCall, prompt: str, workdir: Path, artifact_key: str, milestone_id: str | None,
        max_rate_limit_waits: int,
    ) -> tuple[CLIResult, str]:
        state = call.state
        node = state.node
        rid = node.run_id
        task_id = node.target_id if node.node_kind == "task" else None
        failed: set[rr.RepairTarget] = set()
        active = call.active
        item = active.rounds[-1] if active else None
        wait_started = None
        waits = 0
        attempt = 1 + call.offset
        refundable = True
        heal_charge = None
        void_reason = ""
        stepped_up = took_over = False
        if active:
            prior_events = self.store.get_events(rid, limit=-1)
            voided = self._voided_heal_calls(prior_events, node)
            for event in prior_events:
                if event["kind"] != "repair_routing":
                    continue
                data = evidence._payload(event)
                if (data.get("phase") == "result"
                        and data.get("node_kind") == node.node_kind and data.get("target_id") == node.target_id
                        and data.get("cycle") == state.cycle and data.get("round") == item.round):
                    stepped_up |= bool(data.get("capability_upgrade"))
                    took_over |= bool(data.get("role_takeover"))
                    if (data.get("call_id") not in voided and data.get("status") in _REPAIR_NOT_STARTED
                            and data.get("candidate_target")):
                        failed.add(rr.RepairTarget(**data["candidate_target"]))

        def choose(route: rr.RepairRouting) -> rr.RepairDecision:
            decision = rr.choose_repair(state, route, self_heal=bool(call.active))
            planned = decision.planned
            while decision.action == "wait":
                waiting = decision.wait_target or decision.planned
                remaining = self.store.get_provider_cooldown(waiting.provider)
                elapsed = time.monotonic() - wait_started if wait_started is not None else 0
                if waits < max_rate_limit_waits and elapsed + remaining <= self.cfg.policies.max_quota_sleep_sec + 0.01:
                    return replace(decision, planned=planned, wait_target=waiting)
                available = {t: "unavailable" if t.provider == waiting.provider else value
                             for t, value in route.availability.items()}
                route = replace(route, availability=available)
                decision = rr.choose_repair(state, route, self_heal=bool(call.active))
                if decision.action == "stop":
                    return replace(decision, reason="cooldown_exceeded", planned=planned)
            return decision

        def refund() -> None:
            nonlocal item
            if item and refundable and void_reason:
                if active:
                    if heal_charge and not self.store.void_repair_heal(active, heal_charge, void_reason):
                        raise RepairStopped("stale_heal_charge")
                    return
                if task_id:
                    current = self.store.get_repair_state(node)
                    if rr.registered_dispatch(current) != item or not self.store.void_unstarted_task(current):
                        raise RepairStopped("unverified_task_refund")
                    item = None
                    return
                self.store.commit_repair(
                    node, replace(item, billing_status="voided", void_reason=void_reason),
                    expected_revision=state.revision + 1, request_id=item.trigger_review_id,
                    operation_id=f"void-{state.cycle}-{item.round}-{state.revision}",
                )
                item = None

        while True:
            try:
                self._check_repair_control(rid)
            except RunLimitPause:
                refund()
                raise
            events = self.store.get_events(rid, limit=-1)
            limits = compute_run_limit_state(events)
            if limits["reached"] is not None:
                refund()
                await self._pause_for_limit(rid, limits, role_name=call.snapshot.authorization.escalate_role,
                                            task_id=task_id, milestone_id=milestone_id)
                raise RunLimitPause()
            route = self._repair_route(call, events, failed)
            decision = choose(route)
            option = decision.option
            target = option.target if option else decision.wait_target or decision.planned
            plan_id = uuid.uuid4().hex
            start = rr.repair_start(state, route, self_heal=bool(call.active))
            details = dict(
                routing_id=plan_id, node_kind=node.node_kind, target_id=node.target_id,
                candidate_id=state.candidate.candidate_id, cycle=state.cycle, round=len(state.rounds) + 1,
                valid_rejects=state.valid_rejects, repairs_used=state.repairs_used, repair_limit=state.repair_limit,
                reason=decision.reason, original_target=asdict(start) if start else None,
                writer=asdict(route.writer) if route.writer else None,
                planned_target=asdict(decision.planned) if decision.planned else None,
                candidate_target=asdict(target) if target else None, attempt=attempt,
            )
            if decision.reason == "regression":
                proof = call.regression
                details["regression"] = dict(review_id=proof.review_id, kind="change" if proof.changed_path else "check")
                if proof.changed_path:
                    details["regression"]["issue_id"] = proof.causal_issue(state)
                else:
                    details["regression"].update(previous_pass=proof.previous_pass, current_failure=proof.current_failure)

            def record(**fields: Any) -> None:
                self.store.log_event(rid, "repair_routing", task_id=task_id, milestone_id=milestone_id,
                                     payload={**details, **fields})

            record(phase="plan", status=decision.action)
            status = "cancelled"
            reason = decision.reason
            dispatched = False
            cfg = self.cfg
            try:
                if not target or decision.action == "stop":
                    refund()
                    status = "stopped"
                    raise RepairStopped(reason)
                if decision.action == "wait":
                    remaining = self.store.get_provider_cooldown(target.provider)
                    if wait_started is None:
                        wait_started = time.monotonic()
                    if remaining <= 0:
                        reason = "route_changed"
                        continue

                    def wake() -> bool:
                        self._check_repair_control(rid)
                        latest = self.store.get_events(rid, limit=-1)
                        return (compute_run_limit_state(latest)["reached"] is not None
                                or choose(self._repair_route(call, latest, failed)) != decision
                                or time.monotonic() - wait_started >= cfg.policies.max_quota_sleep_sec)

                    await self._wait_provider_cooldown(rid, target.provider, remaining, wake_check=wake)
                    waits += 1
                    status = "waited"
                    continue

                if target.provider not in cfg.providers or target.role not in cfg.roles:
                    reason = "route_changed"
                    continue
                provider = cfg.providers[target.provider]
                prefix = call.template or self._load_prompt_template(cfg.roles[target.role]).strip()
                full_prompt = f"{prefix}\n\n---\n\n{prompt}" if prefix else prompt

                def reserve(key: str) -> dict[str, Any] | None:
                    nonlocal dispatched, reason, item, active, heal_charge
                    self._check_repair_control(rid)
                    latest = self.store.get_events(rid, limit=-1)
                    if compute_run_limit_state(latest)["reached"] is not None:
                        raise RunLimitPause()
                    current = self._repair_route(call, latest, failed)
                    if (choose(current) != decision or cfg is not self.cfg
                            or current.authorization != route.authorization):
                        reason = "route_changed"
                        return None
                    if (attempt > 1 or call.template) and (not call.unchanged or call.unchanged() is not True):
                        reason = "unknown_write"
                        raise RepairStopped(reason)
                    if item is None:
                        item = rr.RepairRound(
                            len(state.rounds) + 1, rr.repair_trigger(state).review_id, state.candidate,
                            tuple(i.id for i in state.unresolved), call.allowed_files,
                            f"{decision.planned.provider}:{decision.planned.spec}", "charged",
                        )
                    payload = dict(
                        purpose=node.node_kind + "_repair", call_id=plan_id, artifact_key=key,
                        role=target.role, provider=target.provider, model=target.spec, attempt=attempt,
                        cycle=state.cycle, round=item.round, candidate_id=state.candidate.candidate_id,
                        review_id=item.trigger_review_id, node_kind=node.node_kind, target_id=node.target_id,
                    )
                    if call.template:
                        payload.update(template="prompts/repair_v1_worker.md", template_version=1,
                                       template_sha256=hashlib.sha256(call.template.encode()).hexdigest())
                    if active and attempt == call.offset + 1:
                        payload.update(self_heal=True, heal_limit=call.heal_limit)
                    expected = active or (rr.apply_round(state, item) if attempt > 1 else state)
                    dispatched = self.store.register_repair_call(
                        expected, item, last_event=latest[-1]["id"], payload=payload,
                        task_id=task_id, milestone_id=milestone_id,
                    )
                    if not dispatched:
                        reason = "route_changed"
                        if attempt == 1:
                            item = None
                        return None
                    if payload.get("self_heal"):
                        heal_charge = plan_id
                    if active and payload.get("self_heal") and not task_id:
                        active = replace(active, revision=active.revision + 1, repairs_used=active.repairs_used + 1)
                    return payload

                res = await self._dispatch_provider(
                    rid, cfg, target.role, provider, target.spec, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, preserve_artifacts=True,
                    recover_cli_startup_errors=True, skip_on_cooldown=True, reserve_repair=reserve,
                )
                if res is None:
                    reason = "route_changed"
                    continue
                status = res.failure_kind if res.failure_kind in _REPAIR_NOT_STARTED else res.status
                if not dispatched and status in _REPAIR_NOT_STARTED:
                    reason = status
                    failed.add(target)
                    continue
                if status == "ok":
                    self.store.reset_provider_backoff(target.provider, only_if_expired=True)
                    return res, f"{target.provider}:{target.spec}"
                if status == "rate_limited":
                    self.store.trigger_provider_cooldown(
                        target.provider, backoff_schedule=provider.cooldown_backoff_sec,
                        reason=res.failure_excerpt(240), explicit_wait_sec=res.retry_after_sec,
                        reset_at=res.reset_at if res.reliable_reset else None,
                        quota_kind=res.quota_kind or "window_cooldown", rate_limit_summary=res.quota_summary,
                    )
                if not call.unchanged or call.unchanged() is not True:
                    if status in _REPAIR_NOT_STARTED:
                        void_reason = status
                        refund()
                    reason = status if status in _REPAIR_NOT_STARTED and not call.unchanged else "unknown_write"
                    raise RepairStopped(reason)
                refundable = refundable and status in (*_REPAIR_NOT_STARTED, "auth_failed")
                void_reason = status
                if (status != "rate_limited" or res.quota_kind == "billing_exhausted"
                        or self.store.get_provider_cooldown(target.provider) <= 0):
                    failed.add(target)
                attempt += 1
            except _NodeModelReassigned:
                if dispatched:
                    raise
                reason = "node_model_updated"
            except RunLimitPause:
                if not dispatched:
                    refund()
                reason = "pause_or_limit"
                limits = compute_run_limit_state(self.store.get_events(rid, limit=-1))
                if limits["reached"] is not None:
                    await self._pause_for_limit(rid, limits, role_name=target.role,
                                                task_id=task_id, milestone_id=milestone_id)
                raise
            finally:
                if dispatched and status == "cancelled":
                    status, reason = "interrupted", "unknown_write"
                executed = dispatched and status not in (
                    *_REPAIR_NOT_STARTED, "auth_failed", "interrupted", "rate_limited")
                step = executed and option.capability_upgrade and not stepped_up
                takeover = executed and option.role_takeover and not took_over
                stepped_up |= step
                took_over |= takeover
                record(phase="result", status=status, reason=reason, call_id=plan_id if dispatched else None,
                       repairs_used=active.repairs_used if active else state.repairs_used + int(item is not None),
                       actual_target=asdict(target) if executed else None,
                       role_takeover=takeover,
                       capability_upgrade=step,
                       availability_fallback=dispatched and (option.availability_fallback or target != decision.planned))
                if task_id and (step or takeover):
                    transition = {"call_id": plan_id, "task_id": task_id, "attempt": details["attempt"],
                                  "from": f"{start.provider}:{start.spec}", "to": f"{target.provider}:{target.spec}"}
                    if takeover:
                        self.store.log_event(rid, "task_escalated", task_id=task_id, milestone_id=milestone_id,
                                             payload=transition)
                    if step:
                        self.store.log_event(rid, "task_step_up", task_id=task_id, milestone_id=milestone_id,
                                             payload=transition)

    async def _invoke_role(
        self,
        run_id: str,
        role_name: str,
        prompt: str,
        workdir: Path,
        artifact_key: str,
        model_overrides: dict[str, str],
        task_id: str | None = None,
        milestone_id: str | None = None,
        max_rate_limit_waits: int = 4,
        fallback_on_error: bool = False,
        preferred: Sequence[str] = (),
        recover_lineup_cli_errors: bool = False,
        cfg: BatonConfig | None = None,
        review_call: _ReviewCall | None = None,
        repair_call: _RepairCall | None = None,
        reserve_milestone: Callable[[str, str, str], dict[str, Any]] | None = None,
        milestone_targets: Callable[[], tuple[rr.RepairTarget, ...]] | None = None,
        milestone_wake: Callable[[str, str], None] | None = None,
    ) -> tuple[CLIResult, str]:
        """Dispatch a prompt to a logical role with hot-reload, concurrency slots & quota cooldown.

        Authentication failures and exhausted quota waits always advance to the next fallback.
        ``fallback_on_error`` enables fallback for other errors on the normal dispatch path.
        """
        if repair_call:
            # Consume preferred, primary and fallback seats exclusively through the frozen plan.
            return await self._invoke_repair_targets(
                repair_call, prompt, workdir, artifact_key, milestone_id, max_rate_limit_waits,
            )
        cfg = self.cfg if cfg is None else cfg
        if role_name not in cfg.roles:
            raise KeyError(f"Unknown role '{role_name}'. Available roles: {sorted(cfg.roles)}")
        lineup_error: KeyError | None = None
        try:
            role, provider = cfg.resolve_role(role_name, model_overrides=model_overrides)
        except KeyError as exc:
            if not preferred and not recover_lineup_cli_errors:
                raise
            lineup_error = exc
            role, provider = cfg.roles[role_name], None
        if provider is None and not preferred and not recover_lineup_cli_errors:
            raise RuntimeError(f"Role '{role_name}' uses 'host_native' and cannot be invoked as a CLI subprocess.")

        review_preferences = preferred if review_call else ()
        retries: dict[tuple[str, str], int] = {}
        last_auth = None
        prior_failure = None
        if review_call:
            # Scene, primary and fallback seats share the same retry and cooldown budget.
            seats = list(review_call.lineup)
            for done in review_call.prior:
                seat = (done["provider"], done["model"])
                spec = ":".join(seat)
                if done["correction"] != review_call.request.correction:
                    if done["status"] == "ok" and spec in seats:
                        seats.remove(spec)
                        seats.insert(0, spec)
                    continue
                if done.get("login_approved"):
                    continue
                if done["status"] == "auth_failed":
                    last_auth = seat[0]
                else:
                    prior_failure = CLIResult("error", 1, "", done["failure_kind"], 0, []), spec
                if done["status"] == "rate_limited" and done["failure_kind"] != "billing_exhausted":
                    retries[seat] = retries.get(seat, 0) + 1
                    if retries[seat] <= max_rate_limit_waits:
                        continue
                if spec in seats:
                    seats.remove(spec)
            targets = []
            for spec in seats:
                name, _, model = spec.partition(":")
                if name == "host_native" or name not in cfg.providers:
                    self.store.log_event(
                        run_id, "review_target_skipped", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                        payload=review_call.skipped(name, model, "provider_missing"),
                    )
                    continue
                targets.append(FallbackTarget(name, model))
            if not targets:
                if last_auth and not prior_failure and last_auth in cfg.providers:
                    self._raise_review_auth(cfg, last_auth, review_call)
                raise _ReviewerUnavailable(role_name, CLIResult("error", 1, "", "No remaining reviewers", 0, []))
            primary, *fallbacks = targets
            role = replace(role, provider=primary.provider, model=primary.model, fallback=fallbacks)
            provider = cfg.providers[primary.provider]
            lineup_error = None
            preferred = ()
            fallback_on_error = True
            system_prefix = review_call.instructions
        else:
            system_prefix = self._load_prompt_template(role)
        full_prompt = f"{system_prefix.strip()}\n\n---\n\n{prompt}" if system_prefix.strip() else prompt

        def scene_fallback(target: str, reason: str) -> None:
            self.store.log_event(
                run_id, "scene_fallback", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                message=f"{target} unavailable ({reason}); trying the next target for {role_name}",
                payload={"role": role_name, "target": target, "reason": reason},
            )

        direct_scene = None
        for spec in preferred:
            if spec.partition(":")[0] not in cfg.providers:
                scene_fallback(spec, "provider_missing")
                continue
            target_role, target_provider = cfg.resolve_role(role_name, model_overrides={role_name: spec})
            if target_provider is None:
                scene_fallback(spec, "provider_missing")
                continue
            if provider is not None and (target_provider.name, target_role.model) == (provider.name, role.model):
                # The coalesced primary is still a scene selection.
                direct_scene = (target_provider.name, target_role.model)
                break
            target = f"{target_provider.name}:{target_role.model}"
            if self._provider_is_billing_exhausted(target_provider.name):
                scene_fallback(target, "billing_exhausted")
                continue
            if self.store.get_provider_cooldown(target_provider.name) > 0:
                scene_fallback(target, "cooldown")
                continue
            try:
                preferred_result = await self._dispatch_provider(
                    run_id, cfg, role_name, target_provider, target_role.model, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, skip_on_cooldown=True,
                    preserve_artifacts=True, recover_cli_startup_errors=True, review_call=review_call,
                    scene_writer=True,
                )
            except _NodeModelReassigned as reassigned:
                target_provider = reassigned.provider
                target_role = replace(target_role, provider=reassigned.provider.name, model=reassigned.model)
                preferred_result = await self._dispatch_provider(
                    run_id, cfg, role_name, target_provider, target_role.model, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, skip_on_cooldown=True,
                    preserve_artifacts=True, recover_cli_startup_errors=True, review_call=review_call,
                )
            if preferred_result is None:
                scene_fallback(target, "cooldown")
                continue
            if preferred_result.status == "ok":
                self.store.reset_provider_backoff(target_provider.name, only_if_expired=True)
                return preferred_result, target
            if preferred_result.status == "rate_limited":
                wait_sec = self.store.trigger_provider_cooldown(
                    target_provider.name,
                    backoff_schedule=target_provider.cooldown_backoff_sec,
                    reason=preferred_result.failure_excerpt(240),
                    explicit_wait_sec=preferred_result.retry_after_sec,
                    reset_at=preferred_result.reset_at if preferred_result.reliable_reset else None,
                    quota_kind=preferred_result.quota_kind or "window_cooldown",
                    rate_limit_summary=preferred_result.quota_summary,
                )
                q_payload: dict[str, Any] = {"wait_sec": wait_sec, "model": target_role.model}
                if preferred_result.quota_kind == "billing_exhausted":
                    q_payload["quota_kind"] = "billing_exhausted"
                elif preferred_result.reliable_reset and preferred_result.reset_at is not None:
                    q_payload["reset_at"] = preferred_result.reset_at
                self.store.log_event(
                    run_id,
                    "quota_rate_limited",
                    actor=target_provider.name,
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=(
                        f"{target_provider.name} billing quota exhausted"
                        if preferred_result.quota_kind == "billing_exhausted"
                        else f"{target_provider.name} hit rate limit; cooldown {wait_sec:.1f}s"
                    ),
                    payload=q_payload,
                )
            scene_fallback(
                target,
                "billing_exhausted" if preferred_result.quota_kind == "billing_exhausted" else preferred_result.status,
            )

        if lineup_error is not None:
            if recover_lineup_cli_errors:
                raise _ReviewerUnavailable(
                    f"{role.provider}:{role.model}",
                    CLIResult("error", 2, "", str(lineup_error), 0.0, []),
                ) from lineup_error
            raise lineup_error
        if provider is None:
            host_msg = f"Role '{role_name}' uses 'host_native' and cannot be invoked as a CLI subprocess."
            if recover_lineup_cli_errors:
                raise _ReviewerUnavailable(
                    f"host_native:{role.model}",
                    CLIResult("error", 2, "", host_msg, 0.0, []),
                )
            raise RuntimeError(host_msg)

        rate_limit_attempts = 0
        active_provider = provider
        active_model = role.model
        attempted_writers: dict[rr.RepairTarget, CLIResult] = {}

        def writer_fallbacks() -> list[FallbackTarget]:
            if milestone_targets is None:
                return list(role.fallback)
            current = rr.RepairTarget.from_spec(role_name, active_provider.name, active_model)
            return [FallbackTarget(t.provider, t.spec) for t in milestone_targets()
                    if t != current and t not in attempted_writers]

        remaining_fallbacks = writer_fallbacks()
        following_auth_failure = False
        last_non_auth: tuple[CLIResult, str] | None = prior_failure

        def _ready_fallback_available() -> bool:
            for fb in remaining_fallbacks:
                if fb.provider not in cfg.providers:
                    continue
                if self.store.get_provider_cooldown(fb.provider) <= 0 and not self._provider_is_billing_exhausted(fb.provider):
                    return True
            return False

        def _pop_next_fallback(skip_unavailable: bool = False) -> FallbackTarget | None:
            if review_call:
                # Keep cooling targets in the lineup if a ready target fails.
                eligible = (
                    (self.store.get_provider_cooldown(fb.provider), index)
                    for index, fb in enumerate(remaining_fallbacks)
                    if fb.provider in cfg.providers and not self._provider_is_billing_exhausted(fb.provider)
                )
                best = min(eligible, default=None)
                if best is None or best[0] > cfg.policies.max_quota_sleep_sec:
                    return None
                return remaining_fallbacks.pop(best[1])
            while remaining_fallbacks:
                fb = remaining_fallbacks.pop(0)
                if fb.provider not in cfg.providers:
                    continue
                if skip_unavailable and (
                    self.store.get_provider_cooldown(fb.provider) > 0
                    or self._provider_is_billing_exhausted(fb.provider)
                ):
                    continue
                return fb
            return None

        while True:
            if review_call:
                rate_limit_attempts = retries.get((active_provider.name, active_model), 0)
            switch = False
            recheck_after_slot = False
            if remaining_fallbacks:
                cooldown = self.store.get_provider_cooldown(active_provider.name)
                exhausted = self._provider_is_billing_exhausted(active_provider.name)
                recheck_after_slot = review_call is not None and cooldown <= 0
                over_limit = review_call and (exhausted or cooldown > cfg.policies.max_quota_sleep_sec)
                switch = over_limit or ((cooldown > 0 or exhausted) and _ready_fallback_available())
            if switch:
                next_fb = _pop_next_fallback(skip_unavailable=True)
                if next_fb is not None:
                    # A ready alternative can fail while the untried primary recovers.
                    seat = (active_provider.name, active_model)
                    if review_call and not over_limit:
                        remaining_fallbacks.insert(0, FallbackTarget(*seat))
                    reason_tag = "billing_exhausted" if exhausted else "cooldown"
                    target = f"{next_fb.provider}/{next_fb.model}"
                    self.store.log_event(
                        run_id,
                        "role_fallback",
                        actor=role_name,
                        task_id=task_id,
                        milestone_id=milestone_id,
                        message=f"Switching {role_name} to fallback {target}",
                        payload={"reason": reason_tag},
                    )
                    active_provider = cfg.providers[next_fb.provider]
                    active_model = next_fb.model
                    rate_limit_attempts = 0
                    continue

            try:
                res = await self._dispatch_provider(
                    run_id, cfg, role_name, active_provider, active_model, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, preserve_artifacts=bool(preferred or reserve_milestone),
                    recover_cli_startup_errors=recover_lineup_cli_errors, review_call=review_call,
                    skip_on_cooldown=recheck_after_slot,
                    reserve_repair=(lambda key: reserve_milestone(key, active_provider.name, active_model))
                    if reserve_milestone else None,
                    scene_writer=direct_scene == (active_provider.name, active_model),
                    **({"milestone_wake": milestone_wake} if milestone_wake else {}),
                )
            except _ProviderQuotaExhausted:
                if not review_call:
                    raise
                alternative = _pop_next_fallback()
                if alternative is None:
                    raise
                active_provider = cfg.providers[alternative.provider]
                active_model = alternative.model
                continue
            except _NodeModelReassigned as reassigned:
                old_target = f"{active_provider.name}/{active_model}"
                active_provider = reassigned.provider
                active_model = reassigned.model
                if milestone_targets is not None:
                    # A new lock replaces the whole plan, including its remaining fallbacks.
                    # Never turn a previous authentication failure into a second paid attempt.
                    selected = rr.RepairTarget.from_spec(role_name, active_provider.name, active_model)
                    previous = attempted_writers.get(selected)
                    if previous is not None:
                        if previous.status == "auth_failed":
                            self._raise_review_auth(cfg, active_provider.name)
                        return previous, f"{active_provider.name}:{active_model}"
                    provider = active_provider
                    remaining_fallbacks = writer_fallbacks()
                    last_non_auth = None
                    last_auth = None
                rate_limit_attempts = 0
                following_auth_failure = False
                self.store.log_event(
                    run_id,
                    "role_fallback",
                    actor=role_name,
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=f"Switching {role_name} from cooling {old_target} to reassigned {active_provider.name}/{active_model}",
                    payload={"reason": "node_model_updated", "model": f"{active_provider.name}:{active_model}"},
                )
                continue
            if res is None:
                # Cooling began while queued. Re-evaluate every seat before waiting.
                continue
            actor = f"{active_provider.name}:{active_model}"
            if review_call and res.call_id:
                review_call = replace(review_call, prior=(*review_call.prior, dict(
                    correction=review_call.request.correction, provider=active_provider.name,
                    model=active_model, call_id=res.call_id, status=res.status)))
            if milestone_targets is not None and res.call_id:
                attempted_writers[rr.RepairTarget.from_spec(role_name, active_provider.name, active_model)] = res
            if res.status == "auth_failed":
                last_auth = active_provider.name
                if milestone_targets is not None:
                    remaining_fallbacks = writer_fallbacks()
            elif not review_call or res.failure_kind not in ("template_error", "billing_skipped"):
                last_non_auth = res, actor
            if res.status == "ok":
                self.store.reset_provider_backoff(active_provider.name, only_if_expired=True)
                return res, actor

            if res.status == "rate_limited" and res.failure_kind != "billing_skipped":
                is_billing = res.quota_kind == "billing_exhausted"
                wait_sec = self.store.trigger_provider_cooldown(
                    active_provider.name,
                    backoff_schedule=active_provider.cooldown_backoff_sec,
                    reason=res.failure_excerpt(240),
                    explicit_wait_sec=res.retry_after_sec,
                    reset_at=res.reset_at if res.reliable_reset else None,
                    quota_kind=res.quota_kind or "window_cooldown",
                    rate_limit_summary=res.quota_summary,
                )
                q_payload: dict[str, Any] = {"wait_sec": wait_sec, "model": active_model}
                if is_billing:
                    q_payload["quota_kind"] = "billing_exhausted"
                elif res.reliable_reset and res.reset_at is not None:
                    q_payload["reset_at"] = res.reset_at
                self.store.log_event(
                    run_id,
                    "quota_rate_limited",
                    actor=active_provider.name,
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=(
                        f"{active_provider.name} billing quota exhausted"
                        if is_billing
                        else f"{active_provider.name} hit rate limit; cooldown {wait_sec:.1f}s"
                    ),
                    payload=q_payload,
                )
                if following_auth_failure and not review_call:
                    return res, actor
                if is_billing:
                    # Hard balance exhaustion never enters a cooldown loop; try next fallback or escalate immediately.
                    pass
                elif review_call:
                    if rate_limit_attempts < max_rate_limit_waits and wait_sec <= cfg.policies.max_quota_sleep_sec:
                        retries[active_provider.name, active_model] = rate_limit_attempts + 1
                        remaining_fallbacks.append(FallbackTarget(active_provider.name, active_model))
                elif res.reliable_reset and res.reset_at is not None:
                    if _ready_fallback_available():
                        # Zero-wait switch to an already-ready fallback rather than sleeping until reset.
                        pass
                    elif max_rate_limit_waits == 0:
                        if not remaining_fallbacks:
                            return res, actor
                    elif wait_sec <= cfg.policies.max_quota_sleep_sec:
                        # Legacy deterministic resets do not consume the wait budget.
                        continue
                    else:
                        if not any(
                            fb.provider in cfg.providers
                            and not self._provider_is_billing_exhausted(fb.provider)
                            and self.store.get_provider_cooldown(fb.provider) <= cfg.policies.max_quota_sleep_sec
                            for fb in remaining_fallbacks
                        ):
                            raise _ProviderQuotaExhausted(
                                actor,
                                res,
                                reason=(
                                    f"cooldown {wait_sec:.0f}s until reset exceeds "
                                    f"policies.max_quota_sleep_sec ({cfg.policies.max_quota_sleep_sec}s)"
                                ),
                            )
                else:
                    rate_limit_attempts += 1
                    if rate_limit_attempts <= max_rate_limit_waits:
                        continue
            elif res.status != "auth_failed" and ((following_auth_failure and not review_call) or not fallback_on_error):
                return res, actor

            next_fb = _pop_next_fallback(skip_unavailable=False)
            if next_fb is not None:
                fallback = next_fb
                target = f"{fallback.provider}/{fallback.model}"
                if res.status == "rate_limited":
                    message = f"Switching {role_name} to fallback {target}"
                    payload = {"reason": "billing_exhausted"} if res.quota_kind == "billing_exhausted" else None
                else:
                    message = (f"{active_provider.name}/{active_model} failed ({res.status}); switching "
                               f"{role_name} to fallback {target}")
                    payload = {"reason": res.status}
                if actor in review_preferences:
                    scene_fallback(actor, res.status)
                else:
                    self.store.log_event(
                        run_id, "role_fallback", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                        message=message, payload=payload,
                    )
                active_provider = cfg.providers[fallback.provider]
                active_model = fallback.model
                rate_limit_attempts = 0
                following_auth_failure = res.status == "auth_failed"
            else:
                if last_non_auth is not None:
                    # A mixed chain retains the last failure the caller can handle normally.
                    return last_non_auth
                # The responses already establish the auth state. Use the configured login recipe.
                if not last_auth:
                    return res, actor  # The entire lineup was skipped before dispatch.
                login_provider = last_auth if review_call or milestone_targets is not None else provider.name
                self._raise_review_auth(cfg, login_provider, review_call)

    @staticmethod
    def _raise_review_auth(cfg: BatonConfig, provider: str, review: _ReviewCall | None = None) -> None:
        hint = provider_hints(
            ReadinessSnapshot(()), {"drivers": [], "http_api_keys_present": [], "scanned_at": 0.0}, cfg,
        )[provider]
        error = _ProviderAuthExpired(provider, login_cmd=hint.login_cmd, api_key_env=hint.api_key_env)
        if review:
            failed = next(c for c in reversed(review.prior) if c["provider"] == provider
                          and c["status"] == "auth_failed" and not c.get("login_approved")
                          and c["correction"] == review.request.correction)
            error.review_details = dict(review_id=review.request.review_id, call_id=failed["call_id"],
                                        model=failed["model"])
        raise error

    async def _run_gates(
        self, run_id: str, scope: str, target_id: str, commands: list[str], workdir: Path,
        *, task_id: str | None = None, milestone_id: str | None = None, defer_pass_receipts: bool = False,
    ) -> GateSuiteResult:
        """Run a gate suite and record one receipt per command it executed.

        Before each command a ``gate_started`` event names the live log Studio reads while it runs.
        The project's ``gate_timeout_sec`` applies unless a failure retry extended this run's limit.
        """
        timeout_sec = self.cfg.policies.gate_timeout_sec
        extended = diagnosis.extended_gate_timeout(self.store.get_events(run_id, limit=-1))
        if extended is not None:
            timeout_sec = max(timeout_sec, extended)
        suite_id = uuid.uuid4().hex[:8]
        gates_dir = self._runtime_dir(run_id) / "gates"

        def on_command_start(index: int, total: int, command: str) -> Path:
            safe_target = re.sub(r"[^A-Za-z0-9_-]", "_", target_id)[:60]
            log_key = f"{scope}-{safe_target}-{suite_id}-{index}"
            self.store.log_event(
                run_id, "gate_started", task_id=task_id, milestone_id=milestone_id,
                message=f"Gate {index}/{total} started: `{command[:200]}`",
                payload={"scope": scope, "target_id": target_id, "index": index, "total": total,
                         "command": command, "timeout_sec": timeout_sec, "log_key": log_key},
            )
            return gates_dir / f"{log_key}.log"

        suite = await run_gate_suite(
            commands, workdir=workdir, timeout_sec=timeout_sec, on_command_start=on_command_start,
        )
        if not (defer_pass_receipts and suite.passed):
            record_gate_receipts(self.store, run_id, scope, target_id, suite.results,
                                 task_id=task_id, milestone_id=milestone_id)
        return suite

    async def _merge_with_conflict_resolution(
        self,
        run_id: str,
        source_branch: str,
        target_branch: str,
        commit_message: str,
        *,
        gate_commands: list[str] | None,
        scope_id: str,
        on_merged: Callable[[], None] | None = None,
        source_sha: str | None = None,
        legacy_scene: bool = False,
        on_merge_base: Callable[[str], None] | None = None,
        isolate_at: str | None = None,
        on_resolution_attempt: Callable[[list[str]], None] | None = None,
    ) -> MergeResult:
        """Serialize integration merges and dispatch callbacks on the engine event loop."""
        # Isolated resolutions are called by _publish_candidate under the same lock.
        async with (nullcontext() if isolate_at is not None else self._merge_lock):
            if on_merge_base is not None:
                on_merge_base(resolve_ref_sha(self.repo_path, f"refs/heads/{target_branch}"))
            policies = self.cfg.policies
            worktree_root = self._worktree_root()
            squash_merge = partial(merge_branch_into, source_sha=source_sha) if source_sha else merge_branch_into
            if legacy_scene:
                squash_merge = partial(merge_branch_into, source_sha=source_sha, legacy_scene=True)
            if isolate_at is not None:
                if not source_sha or not self._merge_lock.locked():
                    raise GitError("Isolated resolution requires a pinned source and merge lock")
                squash_merge = partial(merge_branch_into, source_sha=source_sha, isolate_at=isolate_at)
            if not policies.auto_resolve_merge_conflicts:
                try:
                    result = merge_branch_with_resolver(
                        self.repo_path, source_branch, target_branch, commit_message, worktree_root,
                        squash_merge=squash_merge, worktree_settings=self.cfg.worktree,
                    )
                except MergeConflictError as exc:
                    if not exc.conflicted_files:
                        raise GitError(str(exc)) from exc
                    raise
                if on_merged is not None:
                    on_merged()
                return result

            loop = asyncio.get_running_loop()
            attempts = 0

            async def resolve_conflict(merge_wt: Path, files: list[str], context: str) -> bool:
                nonlocal attempts
                if attempts == 0:
                    self.store.log_event(
                        run_id, "merge_conflict_detected", message=f"Merge conflict in {scope_id}",
                        payload={
                            "source_branch": source_branch,
                            "target_branch": target_branch,
                            "conflicted_files": files,
                        },
                    )
                role_name = self.cfg.resolve_role_name("conflict_resolver", "critical_executor", "micro_orchestrator")
                template = (self.package_root / "prompts" / "l2_conflict_resolver.md").read_text(encoding="utf-8")
                file_list = "\n".join(f"- `{file}`" for file in files)
                prompt = (
                    f"{template.strip()}\n\n"
                    f"## Merge `{source_branch}` into `{target_branch}`\n\n"
                    f"## Conflicted Files\n{file_list}\n\n"
                    f"## Conflict Context\n{context}"
                )
                run = self.store.get_run(run_id) or {}
                res, _ = await self._invoke_role(
                    run_id=run_id,
                    role_name=role_name,
                    prompt=prompt,
                    workdir=merge_wt,
                    artifact_key=f"merge_{scope_id}_resolve_{attempts + 1}",
                    model_overrides=json.loads(run.get("model_overrides_json") or "{}"),
                )
                attempts += 1
                if on_resolution_attempt is not None:
                    on_resolution_attempt(files.copy())
                return res.status == "ok"

            def resolver(merge_wt: Path, files: list[str], context: str) -> bool:
                return asyncio.run_coroutine_threadsafe(resolve_conflict(merge_wt, files, context), loop).result()

            def gate_checker(merge_wt: Path) -> bool:
                gate = self._run_gates(run_id, "merge", scope_id, gate_commands or [], merge_wt)
                suite = asyncio.run_coroutine_threadsafe(gate, loop).result()
                if environment_error := suite.environment_error:
                    raise _GateEnvironmentError(suite.results[-1].command, environment_error)
                return suite.passed

            merge = asyncio.create_task(asyncio.to_thread(
                merge_branch_with_resolver,
                self.repo_path, source_branch, target_branch, commit_message, worktree_root,
                resolver=resolver,
                gate_checker=gate_checker if gate_commands else None,
                max_attempts=policies.max_conflict_resolve_attempts,
                squash_merge=squash_merge,
                worktree_settings=self.cfg.worktree,
            ))
            merged_ok = False
            try:
                result = await asyncio.shield(merge)
                merged_ok = True
            except MergeConflictError as exc:
                if auth_expired := _caused_by(exc, _ProviderAuthExpired):
                    raise auth_expired from None
                if gate_error := _caused_by(exc, _GateEnvironmentError):
                    raise gate_error from None
                if _caused_by(exc, RunLimitPause):
                    raise RunLimitPause() from exc
                self.store.log_event(
                    run_id, "merge_conflict_failed", message=str(exc),
                    payload={"conflicted_files": exc.conflicted_files, "reason": exc.reason or str(exc)},
                )
                raise
            finally:
                try:
                    # A cancelled waiter must hold the lock until the Git thread finishes cleanup.
                    if not merge.done():
                        await asyncio.gather(merge, return_exceptions=True)
                finally:
                    if not merged_ok and merge.done() and not merge.cancelled() and merge.exception() is None:
                        merged_ok = True
                    if merged_ok and on_merged is not None:
                        on_merged()

            if result["resolved_by_ai"]:
                self.store.log_event(
                    run_id, "merge_conflict_resolved", message=f"Resolved merge conflict in {scope_id}",
                    payload={"conflicted_files": result["conflicts"], "attempts": attempts},
                )
            return result

    # ------------------------------------------------------------------
    # Top-level Run Lifecycle
    # ------------------------------------------------------------------

    async def execute_run(self, run_id: str) -> RunStatus:
        """Execute (or resume) a full pipeline run."""
        run = self.store.get_run(run_id)
        if not run or Path(run["repo_path"]).resolve() != self.repo_path:
            raise ValueError(f"Run '{run_id}' not found in this repository")
        if run["status"] in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.SUPERSEDED):
            # Preserve the historical read-only result of re-executing a failed
            # legacy run. Explicit resume always rejects terminal runs.
            if run["status"] == RunStatus.FAILED and not run["start_sha"]:
                return RunStatus.FAILED
            raise RunTerminalError(run_id, run["status"])
        token = self.store.claim_run_execution(run_id)
        self._run_children[run_id] = set()
        normal_exit = False
        result_status: RunStatus | None = None
        try:
            result_status = await self._execute_run_claimed(run_id)
            normal_exit = True
        finally:
            try:
                children = self._run_children.pop(run_id, set())
                if children:
                    replan = self.store.is_stop_requested(run_id)
                    if not replan and (not normal_exit or result_status == RunStatus.PAUSED):
                        for child in children:
                            if not child.done():
                                child.cancel()
                    try:
                        await asyncio.gather(*children, return_exceptions=True)
                    except BaseException:
                        for child in children:
                            if not child.done():
                                child.cancel()
                        raise
            finally:
                self._limited_runs.discard(run_id)
                self.store.release_run_execution(run_id, token)
        if result_status == RunStatus.FAILED:
            # Outside the execution lock so a retry is never blocked by the diagnosis.
            result_status = await self._after_run_failed(run_id) or result_status
        return result_status

    async def _after_run_failed(self, run_id: str) -> RunStatus | None:
        """Diagnose a run that just failed, read-only and at most once per failure.

        Under ``[diagnosis].auto_apply`` and its guards, the proposal is then applied through the
        same retry transaction as a human's and the run executes once more in this process.
        Never raises. Returns the status after that continuation, or ``None`` when the run stays FAILED.
        """
        result = None
        try:
            result = await diagnosis.auto_diagnose_failed_run(
                self.store, self.cfg, self.repo_path, run_id,
                credentials_path=self.credentials_path,
                # Late-bound so the engine's CLI hook also serves the diagnosis call.
                cli_executor=lambda provider, **kwargs: run_provider_cli(provider, **kwargs),
            )
        except Exception:  # noqa: BLE001 - a diagnosis problem must not surface as a run error
            _LOGGER.exception("Failure diagnosis of run %s did not complete", run_id)
        if not self.cfg.diagnosis.auto_apply:
            return None
        try:
            return await self._auto_apply(run_id, result)
        except Exception:  # noqa: BLE001 - nor may the auto-apply step
            _LOGGER.exception("Auto-applying the diagnosis of run %s did not complete", run_id)
            run = self.store.get_run(run_id)
            return RunStatus(run["status"]) if run and run["status"] != RunStatus.FAILED.value else None

    async def _auto_apply(self, run_id: str, result: dict[str, Any] | None) -> RunStatus | None:
        plan, reason = diagnosis.auto_apply_plan(
            self.store, run_id, result, chained=run_id in self._auto_applying,
            policy=self.effective_approval_policy(run_id),
        )
        detail = ""
        if plan is not None:
            try:
                retried = self.store.retry_failed_run(
                    run_id, **plan, actor="engine", source="auto_apply", setting=diagnosis.AUTO_APPLY_SETTING,
                    before_retry=lambda: handoff.cleanup_takeover_worktrees(
                        self.store, self.repo_path, self.cfg, run_id,
                    ),
                )
            except handoff.HandoffConflictError as exc:
                reason = "takeover_worktree_dirty" if exc.code == "WORKTREE_DIRTY" else "takeover_worktree_unavailable"
                plan, detail = None, str(exc)[:300]
            except (GitError, OSError) as exc:
                plan, reason, detail = None, "takeover_worktree_unavailable", str(exc)[:300]
            except ValueError as exc:  # a rejected option, a busy run, or a run that left FAILED
                plan, reason, detail = None, "retry_rejected", str(exc)[:300]
            else:
                if retried.replayed:
                    plan, reason = None, "already_applied"
        if plan is None:
            payload = {"diagnosis_id": result["diagnosis_id"] if result else None, "reason": reason}
            self.store.log_event(
                run_id, diagnosis.AUTO_APPLY_SKIPPED, message=f"Auto-apply skipped: {reason}",
                payload={**payload, "detail": detail} if detail else payload,
            )
            return None
        # Only this one continuation: a failure inside it is diagnosed but never auto-applied again.
        self._auto_applying.add(run_id)
        try:
            return await self.resume_run(run_id)
        finally:
            self._auto_applying.discard(run_id)

    async def _execute_run_claimed(self, run_id: str) -> RunStatus:
        run = self.store.get_run(run_id)

        try:
            if await self._stop_if_paused(run):
                return RunStatus.PAUSED
            if run["status"] == RunStatus.WAITING_HUMAN:
                return RunStatus.WAITING_HUMAN

            cfg = self.config_loader.reload(force=True)
            try:
                handoff.cleanup_takeover_worktrees(self.store, self.repo_path, cfg, run_id)
            except (GitError, OSError, handoff.HandoffConflictError) as exc:
                if self.store.interrupt_retry_for_takeover(run_id, str(exc)):
                    return RunStatus.FAILED
                raise
            events = self.store.get_events(run_id, limit=-1)
            prior_state = compute_run_limit_state(events)
            is_resume = (
                run["status"] != RunStatus.PENDING.value
                or prior_state["had_limits_event"]
                or any(
                    event.get("kind") in (
                        "run_resumed",
                        "role_invoked",
                        "plan_registered",
                        "panel_started",
                        "human_decision",
                    )
                    for event in events
                )
            )
            reason = "resume" if is_resume else "start"
            if cfg.limits.has_any_limit or prior_state["had_limits_event"]:
                self.store.log_event(
                    run_id,
                    "limits_in_force",
                    actor="engine",
                    message=(
                        "Run limits in force: "
                        f"max_invocations={cfg.limits.max_invocations}, "
                        f"max_model_minutes={cfg.limits.max_model_minutes:g}, "
                        f"max_reported_cost_usd={cfg.limits.max_reported_cost_usd:g}"
                    ),
                    payload={
                        "max_invocations": cfg.limits.max_invocations,
                        "max_model_minutes": cfg.limits.max_model_minutes,
                        "max_reported_cost_usd": cfg.limits.max_reported_cost_usd,
                        "reason": reason,
                    },
                )
            if cfg.limits.has_any_limit:
                self._limited_runs.add(run_id)
            else:
                self._limited_runs.discard(run_id)

            if self._attention_run_id == run_id:
                self._notified_episodes.difference_update(
                    {episode for episode in self._notified_episodes if episode[0] in ("waiting_human", "paused", "failed")}
                )

            with suppress(Exception):
                pricing.trigger_background_pricing_sync(cfg.pricing)

            overrides: dict[str, str] = json.loads(run["model_overrides_json"] or "{}")
            snapshot = run_directory(self.repo_path, run_id) / "00_RFC.md"
            # Once recorded, a missing snapshot must not fall back to mutable input.
            if run["rfc_snapshot_path"] or snapshot.exists() or snapshot.is_symlink():
                rfc_path = run_snapshot_path(snapshot.parent, run["rfc_snapshot_path"])
                if rfc_path is None:
                    raise ValueError("Invalid RFC snapshot path for this run")
            else:
                rfc_path = Path(run["rfc_path"])
            if not rfc_path.exists():
                summary = f"RFC file missing: {rfc_path}"
                self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary)
                await self._emit_attention(
                    run_id, "failed", "error", "RFC file missing", summary, "Restore the RFC file and rerun.",
                )
                return RunStatus.FAILED
            rfc_text = rfc_path.read_text(encoding="utf-8")
            if run["plan_path"] and not Path(run["plan_path"]).is_file():
                raise ValueError(f"Plan file missing or not a file: {run['plan_path']}")

            with windows_wake_lock(cfg.daemon.prevent_sleep_windows):
                dev_branch = self.run_branch(run_id) if run["start_sha"] else cfg.daemon.dev_branch
                if run["start_sha"]:
                    # A deleted run branch must not be silently recreated at main.
                    resolve_ref_sha(self.repo_path, f"refs/heads/{dev_branch}")
                    resolve_ref_sha(self.repo_path, f"refs/heads/{run['base_ref']}")
                if ensure_commit_identity(self.repo_path):
                    self.store.log_event(
                        run_id,
                        "git_identity_defaulted",
                        actor="engine",
                        message=(
                            "Set a default commit identity (VibeBaton <vibebaton@localhost>) "
                            "in this repository's local git config; change it with git config."
                        ),
                        payload={"name": "VibeBaton", "email": "vibebaton@localhost"},
                    )
                base_branch = ensure_git_ready(
                    self.repo_path,
                    base_branch=run["base_ref"] or cfg.daemon.base_branch,
                    dev_branch=dev_branch,
                )
                # Snapshot the base head before any dev change so the final gate can roll back.
                try:
                    create_backup_tag(self.repo_path, run_id, base_branch)
                except GitError as exc:
                    self.store.log_event(run_id, "backup_tag_failed", message=str(exc))

                # Stage 0: Specialist panel (panel mode only); its master spec feeds the planner.
                plan_input = rfc_text
                if run["mode"] == "panel":
                    if await self._stop_if_paused(self.store.get_run(run_id)):
                        return RunStatus.PAUSED
                    master_spec_text = await self._ensure_panel_spec(run_id, rfc_text)
                    if await self._stop_if_paused(self.store.get_run(run_id)):
                        return RunStatus.PAUSED
                    plan_input = f"{rfc_text}\n\n# Panel Master Spec\n\n{master_spec_text}"

                # Stage 1: Planning (or load pre-supplied / already-registered plan)
                if await self._stop_if_paused(self.store.get_run(run_id)):
                    return RunStatus.PAUSED
                plan = await self._ensure_plan(run_id, run, plan_input, overrides)
                current_run = self.store.get_run(run_id)
                if await self._stop_if_paused(current_run):
                    return RunStatus.PAUSED
                if plan is None:
                    return RunStatus(current_run["status"])

                # The engine tracks quota cooldowns, which _invoke_role handles at dispatch.
                catalog = build_model_catalog(self.cfg, None)
                self.store.update_run_status(run_id, RunStatus.RUNNING)
                if await self._stop_if_paused(self.store.get_run(run_id)):
                    return RunStatus.PAUSED

                # A launch may ask to stop here once per run, so nodes can be adjusted before the first task.
                if self._guided_launch_selection(run_id).get("pause_after_plan") is True:
                    tasks = sum(len(milestone.tasks) for milestone in plan.milestones)
                    milestones = len(plan.milestones)
                    prompt = (
                        f"The plan is ready: {milestones} milestone{'s' if milestones != 1 else ''}, "
                        f"{tasks} task{'s' if tasks != 1 else ''}. "
                        "Adjust node models if needed, then confirm to start."
                    )
                    outcome = self.store.wait_for_plan_signoff(run_id, prompt)
                    if outcome == "opened":
                        await self._emit_attention(
                            run_id, "waiting_human", "warning", "Plan signoff required", prompt,
                            "Adjust node models in Studio, then approve to start.",
                            extra={"decision_kind": "plan_signoff"},
                        )
                    if outcome != "decided":
                        return RunStatus(self.store.get_run(run_id)["status"])

                if self.store.repair_contract(run_id) == Contract.V1:
                    self.store.freeze_merge_branches(run_id, base_branch, dev_branch)
                    self._repair_snapshots(run_id, catalog)

                # Stage 2: Milestones
                for index, milestone in enumerate(plan.milestones):
                    m_rows = {m["id"]: m for m in self.store.get_milestones(run_id)}
                    m_row = m_rows[milestone.id]
                    if m_row["status"] == TaskStatus.PASSED.value:
                        continue

                    if index and "milestone_signoff" in self.effective_approval_policy(run_id).gates:
                        previous = plan.milestones[index - 1].id
                        checkpoint = self.store.milestone_checkpoint(run_id, previous)
                        if checkpoint is not None and checkpoint["kind"] == "milestone_passed":
                            commit_sha = json.loads(checkpoint["payload_json"]).get("commit_sha")
                            if not commit_sha:
                                # Older pass events did not store the milestone branch SHA.
                                commit_sha = resolve_ref_sha(self.repo_path, f"refs/heads/{m_rows[previous]['branch_name']}")
                            prompt = f"Milestone {previous} passed. Sign off to start milestone {milestone.id}."
                            if self.store.wait_for_milestone_signoff(run_id, previous, prompt, commit_sha=commit_sha):
                                await self._emit_attention(
                                    run_id, "waiting_human", "warning", "Milestone signoff required", prompt,
                                    "Review the milestone in Studio and approve to continue.", milestone_id=previous,
                                    extra={"decision_kind": "milestone_signoff", "commit_sha": commit_sha},
                                )
                            return RunStatus(self.store.get_run(run_id)["status"])

                    m_branch = m_row["branch_name"]
                    ensure_branch(self.repo_path, m_branch, dev_branch)
                    self.store.update_milestone(run_id, milestone.id, TaskStatus.RUNNING)

                    ok = await self._execute_milestone(
                        run_id=run_id,
                        plan=plan,
                        milestone=milestone,
                        milestone_branch=m_branch,
                        dev_branch=dev_branch,
                        rfc_text=rfc_text,
                        overrides=overrides,
                        catalog=catalog,
                    )
                    current_run = self.store.get_run(run_id)
                    if await self._stop_if_paused(current_run):
                        return RunStatus.PAUSED
                    if not ok:
                        current = RunStatus(current_run["status"])
                        if current in (RunStatus.WAITING_HUMAN, RunStatus.FAILED):
                            return current
                        summary = milestone_failure_summary(
                            self.store.get_events(run_id, limit=-1), milestone.id,
                        )
                        return await self._fail_milestone(
                            run_id, milestone.id, summary, title="Milestone failed",
                            action_hint="Inspect the milestone and its tasks in Studio.",
                        )

                # Stage 3: Ready for L0 Final Gate
                if await self._stop_if_paused(self.store.get_run(run_id)):
                    return RunStatus.PAUSED
                if "final_merge" not in self.effective_approval_policy(run_id).gates:
                    raise ValueError("Run approval policy must include final_merge")
                has_gate_receipts = any(
                    event.get("kind") == "gate_receipt" for event in self.store.get_events(run_id, limit=-1)
                )
                summary = _final_gate_summary(
                    len(plan.milestones), dev_branch, base_branch, has_gate_receipts=has_gate_receipts,
                )
                try:
                    result_sha = resolve_ref_sha(self.repo_path, f"refs/heads/{dev_branch}")
                except GitError:
                    # Legacy callers can supply a fully mocked Git backend in
                    # a non-repository directory. Real repos and all lineage
                    # runs must resolve a result commit before becoming ready.
                    probe = _run_git(self.repo_path, ["rev-parse", "--is-inside-work-tree"], check=False)
                    if run["start_sha"] or probe.returncode == 0 or "not a git repository" not in probe.stderr.lower():
                        raise
                    result_sha = None
                if not self.store.mark_run_ready(run_id, result_sha, summary):
                    return RunStatus(self.store.get_run(run_id)["status"])
                self.store.log_event(run_id, "ready_for_final_gate", message=summary)
                await self._emit_attention(
                    run_id, "ready_for_final_gate", "info", "Ready for final gate", summary,
                    "Open the battle report and review the L0 final gate.",
                )
                return RunStatus.READY_FOR_FINAL_GATE

        except _ProviderAuthExpired as exc:
            await self._request_auth_decision(run_id, exc, candidate_sha=run["start_sha"])
            return RunStatus(self.store.get_run(run_id)["status"])
        except _ProviderQuotaExhausted as exc:
            await self._request_human_decision(run_id, None, str(exc), candidate_sha=run["start_sha"])
            return RunStatus(self.store.get_run(run_id)["status"])
        except _ReviewWaiting:
            return RunStatus(self.store.get_run(run_id)["status"])
        except RunLimitPause:
            await self._stop_if_paused(self.store.get_run(run_id), self._run_children.get(run_id, ()))
            current = self.store.get_run(run_id)
            return RunStatus.WAITING_HUMAN if current["status"] == RunStatus.WAITING_HUMAN else RunStatus.PAUSED
        except Exception as exc:
            current = self.store.get_run(run_id)
            if current and current["status"] == RunStatus.PAUSED and self.store.is_stop_requested(run_id):
                return RunStatus.PAUSED
            self.store.log_event(run_id, "run_exception", message=str(exc))
            summary = f"Unhandled error: {exc}"
            self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary)
            current = self.store.get_run(run_id)
            if current and current["status"] == RunStatus.PAUSED and self.store.is_stop_requested(run_id):
                return RunStatus.PAUSED
            await self._emit_attention(
                run_id, "failed", "error", "Run failed", summary, "Inspect the run events in Studio.",
            )
            return RunStatus.FAILED

    async def _fail_milestone(
        self, run_id: str, milestone_id: str, summary: str, *, title: str, action_hint: str,
    ) -> RunStatus:
        self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary)
        status = RunStatus(self.store.get_run(run_id)["status"])
        if status != RunStatus.FAILED:
            return status  # A concurrent stop can leave the run PAUSED.
        try:
            if is_git_repository(self.repo_path):
                handoff.prepare_takeover_worktree(self.store, self.repo_path, self.cfg, run_id, actor="engine")
        except (GitError, OSError, handoff.HandoffConflictError) as exc:
            self.store.log_event(
                run_id, "worktree_cleanup_warning", actor="engine", milestone_id=milestone_id,
                message=f"Could not prepare takeover worktree: {exc}",
            )
        await self._emit_attention(run_id, "failed", "error", title, summary, action_hint, milestone_id=milestone_id)
        return status

    async def _ensure_panel_spec(self, run_id: str, rfc_text: str) -> str:
        """Run 00_PANEL once and return the master spec; on resume reuse the saved one.

        PanelPhaseError propagates so execute_run fails the run through its normal path.
        """
        run_dir = self._runtime_dir(run_id)
        master_spec = run_dir / "panel" / "master_spec.md"

        cfg = self.cfg
        # A Studio launch records its panel under guided_launch_selection; CLI panel runs record panel_team_selected.
        recorded_panel = self._guided_launch_selection(run_id).get("panel")
        if recorded_panel is None:
            for ev in reversed(self.store.get_events(run_id, limit=-1)):
                if ev.get("kind") != "panel_team_selected":
                    continue
                try:
                    recorded_panel = json.loads(ev.get("payload_json") or "{}")
                except (TypeError, ValueError):
                    recorded_panel = None
                break
        settings = panel_settings_from_plan(cfg.panel, recorded_panel) or (
            cfg.panel if cfg.panel.members else build_default_panel_settings(cfg)
        )
        if master_spec.exists():
            if not settings.cross_review:
                return master_spec.read_text(encoding="utf-8")
            if any(event["kind"] == PANEL_SYNTHESIZED for event in self.store.get_events(run_id, limit=-1)):
                return master_spec.read_bytes().decode("utf-8")
        self.store.update_run_status(run_id, RunStatus.PLANNING)
        if self.store.get_run(run_id)["status"] == RunStatus.PAUSED:
            return ""
        started = time.monotonic()
        panel_cfg = cfg if settings.cross_review else None
        result = await run_panel_phase(
            cfg=cfg,
            settings=settings,
            store=self.store,
            run_id=run_id,
            repo_path=self.repo_path,
            rfc_text=rfc_text,
            invoke_provider=lambda **kwargs: self._invoke_panel_provider(run_id, panel_cfg=panel_cfg, **kwargs),
            run_dir=run_dir,
            metered_dispatch=settings.cross_review or run_id in self._limited_runs,
        )
        self.store.log_event(
            run_id, "stage_completed", actor="panel", message=f"Stage {STAGE_PANEL} completed",
            payload={"stage": STAGE_PANEL, "wall_sec": round(time.monotonic() - started, 3)},
        )
        return result.master_spec_text

    async def _invoke_panel_provider(
        self,
        run_id: str,
        *,
        provider: str,
        model: str,
        prompt: str,
        artifact_key: str,
        fallback: list[FallbackTarget],
        cwd: Path,
        read_only_flags: list[str] | None = None,
        panel_cfg: BatonConfig | None = None,
    ) -> CLIResult:
        """panel.InvokeProvider adapter: cooldown waits, concurrency slots and fallback walking."""
        # Keep the transport in sync with the isolation and prompt selected by the panel phase.
        cfg = panel_cfg or self.cfg
        targets = [(provider, model)] + [(fb.provider, fb.model) for fb in fallback]
        res: CLIResult | None = None
        for name, target_model in targets:
            if name not in cfg.providers:
                continue
            active = cfg.providers[name]
            if read_only_flags is not None:
                # A fallback can be another CLI, so each target gets the flags of its own launcher.
                flags = read_only_flags if name == provider else read_only_cli_flags(active)
                active = _panel_read_only_provider(active, flags)
            res = await self._dispatch_provider(
                run_id, cfg, artifact_key, active, target_model, prompt, cwd, artifact_key,
                record_role=panel_cfg is not None or run_id in self._limited_runs,
            )
            assert res is not None  # Panel calls wait for cooldowns.
            if res.status == "rate_limited":
                self.store.trigger_provider_cooldown(
                    name,
                    backoff_schedule=active.cooldown_backoff_sec,
                    reason=res.failure_excerpt(240),
                    explicit_wait_sec=res.retry_after_sec,
                )
                continue
            if res.status == "ok":
                self.store.reset_provider_backoff(name, only_if_expired=True)
            return res
        if res is None:
            raise RuntimeError(f"No configured provider for panel call {artifact_key} ({provider}/{model})")
        return res

    def _guided_launch_selection(self, run_id: str) -> dict[str, Any]:
        """Payload of the run's latest ``guided_launch_selection`` event; {} when absent or unreadable."""
        for event in reversed(self.store.get_events(run_id, limit=-1)):
            if event["kind"] != "guided_launch_selection":
                continue
            try:
                payload = json.loads(event.get("payload_json") or "{}")
            except (TypeError, ValueError):
                return {}
            return payload if isinstance(payload, dict) else {}
        return {}

    def _run_scene_table(self, run_id: str) -> scene_mode.SceneTable | None:
        scenes = self._guided_launch_selection(run_id).get("scenes")
        if not isinstance(scenes, dict):
            return None
        try:
            return scene_mode.validate_scene_table(scenes.get("table"))
        except ValueError:
            return None

    def _guided_project_size(self, run_id: str) -> str | None:
        """Project size the Guided page launched this run with, from its ``guided_launch_selection`` event.

        CLI, Pro-mode and older runs have no such event (or no size in it) and plan exactly as before.
        """
        lineup = self._guided_launch_selection(run_id).get("lineup")
        size = lineup.get("size") if isinstance(lineup, dict) else None
        return size if size in ("small", "medium", "large") else None

    def _lean_small_plan(self, run_id: str, plan: PlanDAG, actor: str) -> None:
        """Small projects skip per-task review; the plan is otherwise run exactly as the planner wrote it."""
        for milestone in plan.milestones:
            for task in milestone.tasks:
                task.reviewer_role = None
        task_count = sum(len(milestone.tasks) for milestone in plan.milestones)
        if len(plan.milestones) > 1 or task_count > _SMALL_PROJECT_MAX_TASKS:
            self.store.log_event(
                run_id, "plan_size_exceeded", actor=actor,
                message=(f"Small-project plan is larger than suggested: {len(plan.milestones)} milestones, "
                         f"{task_count} tasks (suggested 1 milestone, at most {_SMALL_PROJECT_MAX_TASKS} tasks)."),
            )

    def _resolve_scene_domains(self, run_id: str, plan: PlanDAG) -> None:
        tasks: dict[str, dict[str, str]] = {}
        counts = dict.fromkeys(scene_mode.DOMAINS, 0)
        for milestone in plan.milestones:
            for task in milestone.tasks:
                domain, source = scene_mode.infer_domain(task)
                task.domain = domain
                tasks[task.id] = {"domain": domain, "source": source}
                counts[domain] += 1
        b, f, c = counts["backend"], counts["frontend"], counts["copy"]
        self.store.log_event(
            run_id, "scene_domains_resolved", actor="engine",
            message=f"Task domains: {b} backend, {f} frontend, {c} copy", payload={"tasks": tasks},
        )

    def _normalize_plan_roles(self, run_id: str, plan: PlanDAG) -> None:
        """Map role names the configuration lacks to the defaults before the plan is used."""
        for owner, name, old, new in plan.normalize_roles(self.cfg.roles):
            self.store.log_event(
                run_id, "plan_role_normalized", actor="engine",
                message=f"{owner} {name}: unknown role '{old}' replaced with {new or 'null'}",
            )

    def _lint_registered_plan(self, run_id: str, plan: PlanDAG) -> None:
        """Record advisory diagnostics when the registered plan hash changes."""
        try:
            run = self.store.get_run(run_id)
            snapshot = run_snapshot_path(run_directory(self.repo_path, run_id), run["rfc_snapshot_path"])
            rfc_text = None
            if snapshot is not None and snapshot.is_file():
                with snapshot.open("rb") as handle:
                    data = handle.read(evidence.ARTIFACT_MAX_BYTES + 1)
                if len(data) <= evidence.ARTIFACT_MAX_BYTES:
                    rfc_text = data.decode("utf-8")
            events = self.store.get_events(run_id, limit=-1)
            flow = next(
                (json.loads(event["payload_json"]).get("flow")
                 for event in reversed(events) if event["kind"] == "plan_flow_selected"),
                None,
            )
            report = plan_lint.lint_plan(
                plan, rfc_text=rfc_text, repo_path=self.repo_path,
                confirmed_bindings=evidence._confirmed_bindings(events), lean=flow == "lean",
            )
            previous_hash = next(
                (json.loads(event["payload_json"]).get("plan_sha256")
                 for event in reversed(events) if event["kind"] == "plan_lint_reported"),
                None,
            )
            if previous_hash != report["plan_sha256"]:
                self.store.log_event(run_id, "plan_lint_reported", actor="engine", payload=report)
        except Exception as exc:
            self.store.log_event(run_id, "plan_lint_failed", actor="engine", message=str(exc)[:500])

    async def _ensure_plan(
        self,
        run_id: str,
        run: dict[str, Any],
        rfc_text: str,
        overrides: dict[str, str],
    ) -> PlanDAG | None:
        # Resume from existing plan_path if present
        plan_path_str = run.get("plan_path")
        if plan_path_str:
            raw = json.loads(Path(plan_path_str).read_text(encoding="utf-8"))
            plan = PlanDAG.from_dict(raw)
            self._normalize_plan_roles(run_id, plan)
            registered = self.store.get_milestones(run_id)
            if not registered:
                self.store.register_plan(run_id, plan)
            else:
                # The scheduler uses persisted task states. Model choices may change on
                # resume, but every task must still belong to the same dependency graph.
                stored_tasks = {
                    (row["milestone_id"], row["id"]): set(json.loads(row["spec_json"]).get("depends_on", []))
                    for row in self.store.get_tasks(run_id)
                }
                planned_tasks = {
                    (milestone.id, task.id): set(task.depends_on)
                    for milestone in plan.milestones for task in milestone.tasks
                }
                if ([row["id"] for row in registered] != [m.id for m in plan.milestones]
                        or stored_tasks != planned_tasks):
                    raise SchemaValidationError(
                        "Milestone order, task IDs or dependencies differ from the registered plan. "
                        "Restore the original plan or replan before resuming."
                    )
            self._lint_registered_plan(run_id, plan)
            return plan

        self.store.update_run_status(run_id, RunStatus.PLANNING)
        if self.store.get_run(run_id)["status"] == RunStatus.PAUSED:
            return None
        plan_out = self._runtime_dir(run_id) / "01_PLAN.dag.json"

        size = self._guided_project_size(run_id)
        scene_table = self._run_scene_table(run_id)
        if size == "small":
            # The per-run switch is on unless the launch turned it off.
            lean_flow = self._guided_launch_selection(run_id).get("lean_flow") is not False
            flow, reason = plan_flow(size, run["mode"], rfc_text, lean_flow=lean_flow)
            self.store.log_event(run_id, "plan_flow_selected", message=_PLAN_FLOW_MESSAGES[reason],
                                 payload={"flow": flow, "reason": reason})
            if flow == "lean":
                plan = _lean_flow_plan(rfc_text)
                if scene_table is not None:
                    self._resolve_scene_domains(run_id, plan)
                plan_out.write_text(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
                current = self.store.get_run(run_id)["status"]
                status = RunStatus.PAUSED if current == RunStatus.PAUSED else RunStatus.RUNNING
                self.store.update_run_status(run_id, status, plan_path=str(plan_out))
                self.store.register_plan(run_id, plan)
                self.store.log_event(run_id, "plan_generated", message=f"Plan saved to {plan_out}")
                self._lint_registered_plan(run_id, plan)
                return plan
        prompt = (
            "Convert the following Master RFC into a strict executable PlanDAG JSON.\n"
            "Write ONLY valid JSON (or save it to VIBEBATON_OUTPUT_FILE) matching keys:\n"
            "`rfc_version`, `complexity_tier`, `summary`, `milestones[{id, title, reviewer_role, gate_commands, tasks[{id, title, description, tier, assignee_role, reviewer_role, depends_on, allowed_paths, golden_example, acceptance_criteria, verify_cmd}]}]`.\n\n"
            + (_SMALL_PROJECT_PLAN_RULES if size == "small" else "")
            + (_SCENE_PLAN_RULES if scene_table is not None else "")
            + f"# Master RFC\n\n{rfc_text}"
        )

        planner_model = diagnosis.planner_retry_model(self.store.get_events(run_id, limit=-1))
        if planner_model and planner_model.partition(":")[0] in self.cfg.providers:
            overrides = {**overrides, "tactical_planner": planner_model}

        last_err = ""
        for attempt in range(1, 3):
            attempt_prompt = prompt if not last_err else (
                f"{prompt}\n\n## Previous JSON Schema Error (Fix strictly)\n{last_err}"
            )
            res, actor = await self._invoke_role(
                run_id=run_id,
                role_name="tactical_planner",
                prompt=attempt_prompt,
                workdir=self.repo_path,
                artifact_key=f"plan_attempt_{attempt}",
                model_overrides=overrides,
            )
            if res.status == "rate_limited":
                raise _ProviderQuotaExhausted(actor, res)
            if res.status != "ok":
                last_err = f"Planner CLI failed ({res.status}): {res.failure_excerpt(500)}"
            else:
                try:
                    parsed = extract_json_object(res.text)
                    plan = PlanDAG.from_dict(parsed)
                    self._normalize_plan_roles(run_id, plan)
                    if size == "small":
                        self._lean_small_plan(run_id, plan, actor)
                    if scene_table is not None:
                        self._resolve_scene_domains(run_id, plan)
                    plan_out.write_text(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
                    current = self.store.get_run(run_id)["status"]
                    status = RunStatus.PAUSED if current == RunStatus.PAUSED else RunStatus.RUNNING
                    self.store.update_run_status(run_id, status, plan_path=str(plan_out))
                    self.store.register_plan(run_id, plan)
                    self.store.log_event(run_id, "plan_generated", actor=actor, message=f"Plan saved to {plan_out}")
                    self._lint_registered_plan(run_id, plan)
                    return plan
                except SchemaValidationError as exc:
                    last_err = str(exc)
                    self.store.log_event(run_id, "plan_schema_error", actor=actor, message=last_err)

            if self.store.get_run(run_id)["status"] == RunStatus.PAUSED:
                return None

        summary = f"Planning failed: {last_err}"
        self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary)
        await self._emit_attention(
            run_id, "failed", "error", "Planning failed", summary, "Inspect the planner output and the RFC.",
        )
        return None

    async def _execute_milestone(
        self,
        *,
        run_id: str,
        plan: PlanDAG,
        milestone: MilestoneSpec,
        milestone_branch: str,
        dev_branch: str,
        rfc_text: str,
        overrides: dict[str, str],
        catalog: list[ModelCapability],
    ) -> bool:
        tasks_by_id: dict[str, TaskSpec] = {t.id: t for t in milestone.tasks}
        in_flight: dict[str, asyncio.Task[bool]] = {}
        halted_ids: set[str] = set()
        resumed_reviews: set[tuple[str, str]] = set()
        cancel_on_unwind = False
        # A targeted retry persists its selection. Pause, restart and approvals read the same set.
        selected = diagnosis.targeted_retry(self.store.get_events(run_id, limit=-1), milestone.id)

        try:
            while True:
                # Check for external pause
                if await self._stop_if_paused(self.store.get_run(run_id), in_flight.values()):
                    return False

                db_tasks = {r["id"]: r for r in self.store.get_tasks(run_id, milestone_id=milestone.id)}
                done_ids = {tid for tid, r in db_tasks.items() if r["status"] == TaskStatus.PASSED.value}
                failed_ids = {tid for tid, r in db_tasks.items() if r["status"] == TaskStatus.FAILED.value}
                waiting_ids = {tid for tid, r in db_tasks.items() if r["status"] == TaskStatus.WAITING_HUMAN.value}
                # Approval can arrive while the old coroutine unwinds. Only take a newly
                # queued review once, even if the same held coroutine returns False again.
                reopened = {tid for tid in halted_ids if db_tasks.get(tid, {}).get("status") == TaskStatus.PENDING.value}
                for tid in halted_ids:
                    if db_tasks.get(tid, {}).get("status") == TaskStatus.REVIEWING:
                        state = self.store.get_repair_state(NodeKey(run_id, "task", tid))
                        if state and state.pending and state.pending.kind == "review":
                            key = (tid, state.pending.request.review_id)
                            if key not in resumed_reviews:
                                resumed_reviews.add(key)
                                reopened.add(tid)
                if reopened:
                    halted_ids -= reopened
                    current_run = self.store.get_run(run_id)
                    if (current_run and current_run["status"] == RunStatus.WAITING_HUMAN.value
                            and not waiting_ids and not self.store.list_open_decisions(run_id)):
                        self.store.update_run_status(run_id, RunStatus.RUNNING)

                # Unselected failures stay FAILED: not dispatched, and not blocking the selected tasks.
                parked = failed_ids - set(selected) if selected is not None else set()
                if failed_ids - parked:
                    if in_flight:
                        await asyncio.gather(*in_flight.values(), return_exceptions=True)
                    self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                    return False

                if waiting_ids and not in_flight:
                    task_ids = sorted(waiting_ids)
                    lines: list[str] = []
                    for tid in task_ids:
                        title = tasks_by_id[tid].title if tid in tasks_by_id else ""
                        label = f"{tid}（{title}）" if title else tid
                        err = str(db_tasks[tid]["last_error"] or "").strip()
                        lines.append(f"{label}：{err}" if err else label)
                    human_prompt = "\n".join(lines) if lines else f"Milestone {milestone.id} requires human decision."
                    opened_tasks = {item["task_id"] for item in self.store.list_open_decisions(run_id)}
                    for tid in task_ids:
                        if tid in opened_tasks:
                            continue
                        # Legacy tasks have no row. Re-read in case approval raced with the task snapshot.
                        task = self.store.get_task(run_id, tid)
                        if task and task["status"] == TaskStatus.WAITING_HUMAN:
                            self.effective_approval_policy(run_id)
                            self.store.open_decision(run_id, "general", milestone.id, tid, None, prompt=task["last_error"])
                    self.store.set_waiting_human_prompt(run_id, human_prompt)
                    for tid in task_ids:
                        await self._emit_attention(
                            run_id, "waiting_human", "warning", "Human decision required", human_prompt,
                            "Review and resolve the blocker in Studio.", milestone_id=milestone.id, task_id=tid,
                        )
                    return False

                if done_ids == tasks_by_id.keys():
                    break

                # Schedule all ready tasks whose dependencies are satisfied
                for tid, spec in tasks_by_id.items():
                    if tid in done_ids or tid in in_flight or tid in waiting_ids or tid in halted_ids:
                        continue
                    if parked and tid not in selected:
                        continue  # Until every failure is resolved, only the selected tasks run.
                    if all(dep in done_ids or dep not in tasks_by_id for dep in spec.depends_on):
                        if not self.store.try_dispatch_task(run_id, tid, resume_existing=True):
                            break
                        task = asyncio.create_task(
                            self._execute_task(
                                run_id=run_id,
                                plan=plan,
                                milestone_id=milestone.id,
                                spec=spec,
                                milestone_branch=milestone_branch,
                                overrides=overrides,
                                catalog=catalog,
                            )
                        )
                        in_flight[tid] = task
                        children = self._run_children.get(run_id)
                        if children is not None:
                            children.add(task)
                            task.add_done_callback(children.discard)

                if not in_flight:
                    if await self._stop_if_paused(self.store.get_run(run_id)):
                        return False
                    if halted_ids:
                        return False
                    if parked:
                        # No milestone review, no downstream work and no automatic retry of the rest.
                        remaining = sorted(parked)
                        self.store.log_event(
                            run_id, "targeted_retry_incomplete", milestone_id=milestone.id,
                            message=f"Selected tasks finished; still failed: {', '.join(remaining)}",
                            payload={"task_ids": list(selected), "remaining_task_ids": remaining},
                        )
                        self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                        await self._fail_milestone(
                            run_id, milestone.id,
                            f"Milestone {milestone.id}: tasks still failed: {', '.join(remaining)}",
                            title="Failed tasks remain", action_hint="Retry the remaining failed tasks in Studio.",
                        )
                        return False
                    message = "No runnable tasks remaining before milestone completion."
                    self.store.log_event(
                        run_id,
                        "dag_deadlock",
                        milestone_id=milestone.id,
                        message=message,
                    )
                    self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                    summary = f"Milestone {milestone.id}: {message}"
                    await self._fail_milestone(
                        run_id, milestone.id, summary, title="Milestone DAG deadlock",
                        action_hint="Inspect task dependencies in the plan.",
                    )
                    return False

                done_futures, _ = await asyncio.wait(
                    in_flight.values(), timeout=self.cfg.daemon.poll_interval_sec,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                completed_keys = [k for k, fut in in_flight.items() if fut in done_futures]
                for k in completed_keys:
                    fut = in_flight.pop(k)
                    if not fut.result():
                        halted_ids.add(k)
        except BaseException as exc:
            if (
                isinstance(exc, (asyncio.CancelledError, RunLimitPause))
                or not isinstance(exc, Exception)
                or self._run_children.get(run_id) is None
            ):
                cancel_on_unwind = True
            raise
        finally:
            if in_flight and cancel_on_unwind:
                if not self.store.is_stop_requested(run_id):
                    for remaining_task in in_flight.values():
                        if not remaining_task.done():
                            remaining_task.cancel()
                if self._run_children.get(run_id) is None:
                    await asyncio.gather(*in_flight.values(), return_exceptions=True)

        # Milestone Mechanical Gate
        gate_ok = await self._run_milestone_gate_and_review(
            run_id=run_id,
            milestone=milestone,
            milestone_branch=milestone_branch,
            dev_branch=dev_branch,
            rfc_text=rfc_text,
            overrides=overrides,
        )
        return gate_ok

    @staticmethod
    def _resolve_task_worker_model(
        task: TaskSpec,
        cfg: BatonConfig,
        catalog: list[ModelCapability],
        role_name: str,
        overrides: dict[str, str],
        step_up_target: tuple[str, str] | None,
        *, repair_v1: bool = False,
    ) -> tuple[str, str, str, bool]:
        """Resolve a worker target and indicate whether it honors the planner's pin."""
        if role_name in overrides:
            role, _ = cfg.resolve_role(role_name, model_overrides=overrides)
            return role.provider, role.model, f"Applied explicit model override for {role_name}.", False
        if step_up_target is not None and step_up_target[0] in cfg.providers:
            provider, model = step_up_target
            return provider, model, "Stepped up after reaching the task retry limit.", False

        pin = None
        if task.pinned and task.assigned_model:
            pin = parse_model_spec(task.assigned_model, cfg.roles[task.assignee_role].provider, cfg.providers)
            if repair_v1 and pin[0] == "claude_sub":
                base, suffix, effort = pin[1].partition("@")
                canonical = rr.canonical_repair_model(pin[0], base)
                for cap in catalog:
                    model = cap.model.partition("@")[0]
                    if cap.provider == pin[0] and rr.canonical_repair_model(pin[0], model) == canonical:
                        pin = pin[0], model + suffix + effort
                        task = replace(task, assigned_model=":".join(pin))
                        break
        if repair_v1 and pin:
            # Resolve a pin's inherited speed in its original execution seat.
            pin = pin[0], allocation._with_role_speed(cfg.roles[task.assignee_role], *pin)
            task = replace(task, assigned_model=":".join(pin))
        if role_name != task.assignee_role:
            # Reallocate for the specialist role while retaining the original provider of a pin.
            task = replace(
                task, assignee_role=role_name, tier=TaskTier.CRITICAL,
                assigned_model=":".join(pin) if pin else None,
            )

        role = cfg.roles[role_name]
        if (
            catalog and not task.assigned_model and role.provider in cfg.providers and role.model.strip()
            and all((cap.provider, cap.model) != (role.provider, role.model) for cap in catalog)
        ):
            # A model added by hot reload can become the role default before the next catalog is built.
            return role.provider, role.model, "Using the hot-reloaded role default.", False

        provider, model, reason = resolve_task_allocation(
            task, cfg, catalog, cfg.policies.budget_profile, execution_only=repair_v1,
        )
        if repair_v1 and pin:
            capability = allocation._find_capability(catalog, *pin)
            pin = (pin[0], allocation._with_role_speed(role, *pin)) if capability and capability.ready else None
        return provider, model, reason, (provider, model) == pin

    @staticmethod
    def _task_regression(state: rr.NodeState) -> rr.RegressionProof | None:
        if not state.current_rounds or not state.current_reviews:
            return None
        review = state.current_reviews[-1].review
        explanations = {check.id: check.evidence for check in review.issue_checks}
        for issue in state.unresolved:
            proof = rr.RegressionProof(review.request.review_id, changed_path=issue.finding.file,
                                       violation=explanations.get(issue.id, review.escalate_reason))
            if proof.verified(state) and proof.causal_issue(state) == issue.id:
                return proof
        return None

    def _initial_candidate_review(
        self, state: rr.NodeState, spec: TaskSpec | MilestoneSpec, gates: evidence.GateEvidence,
        workdir: Path, max_chars: int, *, initial: bool = True,
    ) -> evidence.ReviewSample:
        candidate = state.candidate
        # The initial diff is delivery context, not a claimed repair delta.
        diff = _run_git(workdir, ["diff", "--no-ext-diff", "--no-textconv", "--binary",
                                  candidate.base_sha, candidate.candidate_sha, "--"]).stdout
        artifacts = {"H1": diff or "No changes relative to " + candidate.base_sha}
        before = None
        if state.rounds and state.rounds[-1].output_candidate == candidate:
            before = state.rounds[-1].input_candidate
        elif state.cycle and state.superseded_candidates:
            before = state.superseded_candidates[-1]
        if before and before.tree_sha != candidate.tree_sha:
            artifacts["H2"] = _run_git(workdir, ["diff", "--no-ext-diff", "--no-textconv", "--binary",
                                                 before.candidate_sha, candidate.candidate_sha, "--"]).stdout
        tracked = set(git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", candidate.tree_sha]))
        milestone = isinstance(spec, MilestoneSpec)
        children = tuple(child for task in spec.tasks if
                         (child := self.store.get_repair_state(NodeKey(state.node.run_id, "task", task.id)))) if milestone else ()
        paths = set(git_ops.delivery_paths(workdir, candidate))
        for issue in rr._issue_index(state, children).values():
            paths.add(issue.finding.file)
            paths.update(p.path for p in issue.finding.related_paths)
        if not milestone and not paths:
            paths.update(spec.allowed_paths)
        for index, path in enumerate(sorted(paths & tracked), 1):
            artifacts[f"F{index}"] = json.dumps(dict(path=path, first_line=1, tree=candidate.tree_sha,
                code=git_ops.repair_source(workdir, candidate.tree_sha, path)), ensure_ascii=False)
        refs = []
        for key, content in artifacts.items():
            kind = "change" if key.startswith("H") else "file"
            digest = hashlib.sha256(content.encode()).hexdigest()
            refs.append(rr.EvidenceRef(key, kind, f"{candidate.tree_sha}/{kind}/{digest}"))
        material = rr.CandidateEvidence(candidate, (*refs, *gates.refs), gates.suite, {}, delta_present="H2" in artifacts)
        kind = "scene_core_review" if state.duty.scene_slot and not state.duty.original_role else "task"
        if milestone:
            selected = select_required_issues(state, material, {}, children)
            request = ReviewRequest(uuid.uuid4().hex, candidate, "milestone", selected.required_issue_ids,
                                    material.refs, no_commands=not spec.gate_commands)
        else:
            selected = select_required_issues(state, material, {})
            request = ReviewRequest(uuid.uuid4().hex, candidate, kind, selected.required_issue_ids,
                                    material.refs, selected.reused, no_commands=not spec.verify_cmd)
            if initial:
                started = replace(state, pending=Pending("review", request))
                git_ops.seal_candidate_ref(self.repo_path, candidate)
                self.store.commit_repair(state.node, started, operation_id="start/" + request.review_id,
                                         expected_revision=None, request_id=None)
        events = self.store.get_events(state.node.run_id, limit=-1)
        digest = next((evidence._payload(e).get("rfc_sha256") for e in events
                       if e["kind"] == "repair_started" and e["task_id"] == (None if milestone else spec.id)
                       and (not milestone or e["milestone_id"] == spec.id)), None)
        if not digest:
            raise SchemaValidationError("Missing review RFC snapshot")
        return evidence.ReviewSample(request, spec, digest, material, artifacts, max_chars, workdir=workdir)

    async def _recheck_merge(
        self, state: rr.NodeState, workdir: Path, candidate: rr.Candidate, mid: str,
        overrides: dict[str, str],
    ) -> tuple[rr.NodeState, rr.ProgressFacts, ReviewVerdict | None]:
        node = state.node
        rid = node.run_id
        spec = self._repair_plan(node)
        task = isinstance(spec, TaskSpec)
        commands = ((spec.verify_cmd,) if spec.verify_cmd else ()) if task else tuple(spec.gate_commands)
        self._check_repair_control(rid)
        gates = await self.validate_candidate(candidate, workdir)
        proposed = replace(state, candidate=candidate, gate_suite=gates.suite)
        deferrals = [] if task else self.store.open_scope_deferrals(rid, mid)
        ids = tuple(d["deferral_id"] for d in deferrals)
        facts = rr.ProgressFacts(candidate, commands, gates.suite, (), ids)
        if not state.review_required:
            return proposed, facts, None
        sample = self._initial_candidate_review(proposed, spec, gates, workdir, 256_000, initial=False)
        request = sample.request
        role = state.duty.reviewer(self.cfg.roles)
        if not self.store.commit_repair(
            node, rr.ReviewDispatch(request, gates.suite), expected_revision=state.revision,
            operation_id="queue/" + request.review_id, request_id=None,
        ):
            raise RepairStopped("merge_review_unavailable")
        if role is None or role in ("critical_executor", "bulk_worker", "tactical_planner"):
            queued = self.store.get_repair_state(node)
            self.store.commit_repair(
                node, ReviewFailure(request, "reviewer_unavailable", "", unavailable=True),
                expected_revision=queued.revision, request_id=request.review_id,
                operation_id="missing-seat/" + request.review_id)
            raise _ReviewWaiting()
        manual = diagnosis.node_models(self.store.get_events(rid, limit=-1), node.node_kind, spec.id).review_model
        verdict = await self._run_review(
            run_id=rid, reviewer_role=role, target_id=spec.id, context_title=spec.title,
            acceptance_criteria=spec.acceptance_criteria if task else [], diff_text="", workdir=workdir,
            artifact_key="review_" + request.review_id, task_id=spec.id if task else None, milestone_id=mid,
            overrides={**overrides, role: manual} if manual else overrides,
            preferred=() if manual else state.duty.scene_slot, cfg=self.cfg, review_sample=sample,
            pending_scope_deferrals=deferrals)
        current = self.store.get_repair_state(node)
        if not current or not current.reviews or current.reviews[-1].review.request.review_id != request.review_id:
            raise RepairStopped("merge_recheck_failed")
        if verdict.verdict == VerdictKind.PLAN_AMENDMENT:
            self.effective_approval_policy(rid)
            self.store.open_decision(rid, "task_scope_amendment" if task else "milestone_amendment",
                                     mid, spec.id if task else None, candidate.candidate_sha,
                                     prompt=verdict.escalate_reason or verdict.summary)
            raise _ReviewWaiting()
        if verdict.verdict != VerdictKind.PASS:
            raise RepairStopped("merge_candidate_rejected")
        sample.indexed_artifacts(self.store.get_events(rid, limit=-1), workdir=workdir)
        return current, facts, verdict

    async def _publish_candidate(
        self, state: rr.NodeState, facts: rr.ProgressFacts, path: rr.MergePath, workdir: Path,
        source: str, target: str, message: str, mid: str, overrides: dict[str, str],
        *, active: rr.NodeState | None = None,
    ) -> tuple[rr.NodeState, rr.ProgressFacts, git_ops.MergeFacts, ReviewVerdict | None]:
        """Called under the merge lock, held through the caller's completion transaction."""
        rid = state.node.run_id
        original = state.candidate
        before = resolve_ref_sha(workdir, "refs/heads/" + target)
        if active and before != original.base_sha:
            raise RepairStopped("milestone_moved")
        rewrite = None
        verdict = None
        # A clean rebase can also require rechecking. Only a resolver attempt represents a conflict.
        resolutions: list[list[str]] = []
        try:
            try:
                ready = prepare_candidate_merge(workdir, state, facts, path, source, target)
            except MergeConflictError:
                if active or not self.cfg.policies.auto_resolve_merge_conflicts:
                    raise
                await self._merge_with_conflict_resolution(
                    rid, source, target, message, gate_commands=None, scope_id=state.node.target_id,
                    source_sha=original.candidate_sha, isolate_at=before, on_resolution_attempt=resolutions.append)
                raise GitError("Resolution did not produce an isolated candidate")
        except git_ops.MergeRecheckRequired as exc:
            rewrite = exc

        checkout = workdir
        original_source = None
        try:
            if rewrite:
                # A scoped worker receipt is tied to its exact output. Never rebind it to resolver edits.
                if (active or any(r.billing_status == "charged" for r in state.current_rounds)
                        or state.current_reviews and state.current_reviews[-1].review.deferred_items):
                    raise MergeConflictError(source, target, [], reason=str(rewrite))
                sha = rewrite.candidate_sha
                if sha == before:
                    raise MergeConflictError(source, target, [], reason="Resolution dropped the entire delivery")
                if _run_git(workdir, ["show", "-s", "--format=%P", sha]).stdout.strip() != before:
                    raise GitError("Resolution base changed")
                candidate = replace(original, candidate_id=uuid.uuid4().hex, base_sha=before, candidate_sha=sha,
                                    tree_sha=_run_git(workdir, ["rev-parse", sha + "^{tree}"]).stdout.strip())
                if not set(git_ops.delivery_paths(workdir, candidate)) <= set(git_ops.delivery_paths(workdir, original)):
                    raise MergeConflictError(source, target, [], reason="Resolution exceeded delivery paths")
                original_source = ("refs/heads/" + source, original.candidate_sha)
                source = rewrite.branch
                isolated = self._worktree_root() / ("recheck-" + candidate.candidate_id)
                git_ops.create_worktree(self.repo_path, isolated, None, sha)
                checkout = isolated
                _run_git(checkout, ["switch", "--no-guess", source])
                git_ops.seal_candidate_ref(self.repo_path, candidate)
                try:
                    state, facts, verdict = await self._recheck_merge(state, checkout, candidate, mid, overrides)
                except RepairGateFailed as exc:
                    if not resolutions or exc.suite.environment_error:
                        raise
                    conflict = MergeConflictError(original_source[0].removeprefix("refs/heads/"), target,
                                                  resolutions[0], reason="gate rejected resolution")
                    self.store.log_event(
                        rid, "merge_conflict_failed", message=str(conflict),
                        payload={"conflicted_files": conflict.conflicted_files, "reason": conflict.reason},
                    )
                    raise conflict from exc
                if git_ops.check_sealed_candidate(workdir, original) != original_source[0]:
                    raise GitError("Original checkout changed during recheck")
                ready = prepare_candidate_merge(checkout, state, facts, path, source, target)
            intent = ready.merge_intent
            if intent.target_before != before or (active and intent.expected_tree != original.tree_sha):
                raise RepairStopped("merge_target_moved")
            self._check_repair_control(rid)
            if path == rr.MergePath.TASK and not state.review_required:
                git_ops.seal_candidate_ref(self.repo_path, state.candidate)
            else:
                git_ops.check_candidate_ref(self.repo_path, state.candidate)
            recorded = self.store.record_merge_intent(state, facts, intent, active=active)
            proof = git_ops.merge_branch_into(checkout, source, target, message, self._worktree_root(),
                                              source_sha=intent.source_sha, intent=intent,
                                              original_source=original_source)
            if not proof or git_ops.read_merge_facts(checkout, intent) != proof:
                raise GitError("Missing merge receipt")
            rr.require_completion(ready, facts, intent=intent, result_sha=proof.result_sha,
                                  target_sha=proof.target_sha, target_tree=proof.target_tree)
            if resolutions:
                self.store.log_event(
                    rid, "merge_conflict_resolved", message=f"Resolved merge conflict in {state.node.target_id}",
                    payload={"conflicted_files": resolutions[0], "attempts": len(resolutions)},
                )
            return recorded, facts, proof, verdict
        finally:
            if checkout != workdir:
                git_ops.remove_worktree(self.repo_path, checkout, expected_branch=source, allow_detached=True,
                                         force=True, worktree_settings=self.cfg.worktree)

    def _open_retry_cycle(self, state: rr.NodeState, cycle: int, *,
                          handback: rr.Candidate | None = None) -> rr.NodeState:
        """Only a stored, targeted retry may rebind an unchanged sealed candidate."""
        if cycle == state.cycle:
            return state
        node = state.node
        events = self.store.get_events(node.run_id, limit=-1)
        if (rr.node_cycle(events, node) != cycle or cycle <= state.cycle or state.merge_intent
                or rr.registered_dispatch(state) or state.pending and state.pending.kind != "repair"):
            raise RepairStopped("unsettled_retry")
        git_ops.check_candidate_ref(self.repo_path, state.candidate)
        scope = rr.RetryScope.from_event(next(e for e in events if e["id"] == cycle))
        current = handback or replace(state.candidate, cycle=cycle, candidate_id=uuid.uuid4().hex)
        git_ops.seal_candidate_ref(self.repo_path, current)
        opened = self.store.commit_repair(
            node, rr.CycleOpening(scope, current), operation_id="open-cycle/" + str(cycle),
            expected_revision=state.revision, request_id=state.pending.request.review_id if state.pending else None)
        if not opened or opened.cycle != cycle or opened.candidate != current:
            raise RepairStopped("stale_retry_cycle")
        return opened

    @staticmethod
    def _accepted_pass(state: rr.NodeState) -> bool:
        return bool(not state.pending and not state.unresolved and state.reviews
                    and state.reviews[-1].effective_verdict == VerdictKind.PASS
                    and state.reviews[-1].review.request.candidate == state.candidate
                    and state.reviews[-1].gate_suite == state.gate_suite)

    def _read_repair_receipt(self, row: dict, baseline: rr.RepairBaseline) -> tuple[rr.RepairReceipt, bytes]:
        key = row.get("evidence_key", "")
        if not re.fullmatch(r"repair/[0-9a-f]{32}", key):
            raise RepairStopped("invalid_receipt_key")
        root = self._runtime_dir(baseline.candidate.node.run_id)
        path = root / (key + ".json")
        try:
            if path.resolve().parent != root.resolve() / "repair" or path.is_symlink():
                raise RepairStopped("wrong_receipt_path")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != row.get("details_digest"):
                raise RepairStopped("changed_repair_receipt")
            raw = json.loads(data)["receipt"]
            receipt = rr.RepairReceipt(baseline, tuple(rr.RepairItem(**{**r, "files": tuple(r["files"])})
                                                       for r in raw["repairs"]))
            if raw["baseline"] != asdict(baseline):
                raise RepairStopped("changed_repair_baseline")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise RepairStopped("unreadable_repair_receipt") from exc
        return receipt, data

    def _recovered_review(
        self, state: rr.NodeState, spec: TaskSpec | MilestoneSpec, workdir: Path,
    ) -> tuple[evidence.ReviewSample, evidence.GateEvidence] | None:
        """Rebuild only an unclaimed review. The sealed input, receipts and evidence must all agree."""
        node, candidate = state.node, state.candidate
        events = self.store.get_events(node.run_id, limit=-1)
        accepted = self._accepted_pass(state)
        request = state.reviews[-1].review.request if accepted else state.pending.request if state.pending else None
        if request and not accepted:
            # Only a completed transport failure (or an explicitly approved login) can change seats.
            completed = {c["call_id"] for c in self._review_history(request)
                         if c.get("login_approved") or c.get("status") in ("error", "timeout", "stalled", "rate_limited")}
            if any(e["kind"] == "role_invoked" and (p := evidence._payload(e)).get("review_id") == request.review_id
                   and p.get("correction", 0) == request.correction and p.get("call_id") not in completed for e in events):
                return None
        milestone = isinstance(spec, MilestoneSpec)
        commands = tuple(spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else [])
        if state.gate_suite:
            suite_id = state.gate_suite.gate_suite_id
        elif commands:
            # The repair and receipt are stored together, just before the review is queued.
            ids = set(evidence.live_gate_suites(candidate, events))
            if len(ids) != 1 or not all(ids) or request:
                raise RepairStopped("missing_or_ambiguous_gate_suite")
            suite_id = ids.pop()
        else:
            suite_id = uuid.uuid4().hex  # No commands, receipts or suite are created.
        gates = evidence.index_gate_suite(rr.ValidationRound(candidate, suite_id, commands), events, workdir=workdir)
        if request and gates.suite != state.gate_suite:
            raise RepairStopped("review_gate_changed")
        last = state.rounds[-1] if state.rounds else None
        if last and last.output_candidate == candidate and last.issue_ids:
            git_ops.check_candidate_ref(self.repo_path, last.input_candidate)
            baseline = rr.RepairBaseline(last.input_candidate, last.round)
            key = "repair/" + candidate.candidate_id
            sealed = [p for e in events if e["kind"] == "repair_scope_checked"
                      and (p := evidence._payload(e)).get("candidate") == asdict(candidate)
                      and p.get("result") == "pending_review"]
            if (len(sealed) != 1 or sealed[0].get("evidence_key") != key or last.receipt_key != key
                    or sealed[0].get("baseline") != asdict(baseline)):
                raise RepairStopped("missing_sealed_repair")
            receipt, _ = self._read_repair_receipt(sealed[0], baseline)
            delta = git_ops.collect_repair_delta(workdir, baseline, candidate)
            children = tuple(child for t in spec.tasks if
                             (child := self.store.get_repair_state(NodeKey(node.run_id, "task", t.id)))) if milestone else ()
            material, artifacts = self._repair_review_data(state, delta, receipt, gates, workdir, children)
            selection = select_required_issues(state, material, {}, children)
            rebuilt = ReviewRequest(uuid.uuid4().hex, candidate, node.node_kind, selection.required_issue_ids,
                                    material.refs, selection.reused, no_commands=not commands)
            hashes = {evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
            if len(hashes) != 1 or not all(hashes):
                raise RepairStopped("missing_review_snapshot")
            approvals, limitations = self._repair_review_notes(state, children, events, last.input_candidate)
            sample = evidence.ReviewSample(rebuilt, spec, hashes.pop(), material, artifacts, 256_000, workdir=workdir,
                                           approvals=approvals, known_limitations=limitations)
        else:
            sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000, initial=False)
        if request:
            kind = request.review_kind if request.review_kind == "task_scope_review" else sample.request.review_kind
            if request != replace(sample.request, review_id=request.review_id, correction=request.correction,
                                  review_kind=kind):
                raise RepairStopped("review_material_changed")
            sample = replace(sample, request=request)
        sample.indexed_artifacts(events)
        return sample, gates

    async def _restart_v1_task(
        self, node: NodeKey, spec: TaskSpec, milestone_id: str, branch: str, worktree_dir: Path,
        start_time: float, *, plan: PlanDAG, milestone_branch: str, overrides: dict[str, str], actor: str,
        allowed_paths: list[str],
    ) -> bool:
        """Continue a recorded task after a restart, a limit resume or an approval. Never dispatch twice.

        Reconcile a proven merge, resume a stored rejection or rebuild a sealed review.
        Uncertain or already dispatched calls retain their checkout, ledger and evidence.
        """
        view = self.store.read_recovery(node)
        state = view.state or self.store.pending_task_merge(node)
        if not state:
            raise RepairStopped("missing_task_recovery")
        point = rr.recovery_point(state)
        facts = dict(recovery_point=point.value, cycle=state.cycle, candidate_id=state.candidate.candidate_id)

        def stop(reason: str, **extra: Any) -> bool:
            self.store.log_event(node.run_id, "repair_stopped", task_id=spec.id, milestone_id=milestone_id,
                                 payload=dict(reason=reason, **facts, **extra))
            task = self.store.get_task(node.run_id, spec.id)
            if (task["status"] in (TaskStatus.RUNNING, TaskStatus.REVIEWING, TaskStatus.GATE_CHECKING)
                    and self.store.get_run(node.run_id)["status"] != RunStatus.PAUSED
                    and not self.store.list_open_decisions(node.run_id)):
                self.store.update_task(node.run_id, spec.id, status=TaskStatus.FAILED, last_error=reason)
            return False

        try:
            ref = git_ops.check_candidate_ref(self.repo_path, state.candidate)
        except git_ops.CandidateRefError as exc:
            return stop("candidate_ref_" + exc.reason, candidate_ref=exc.ref)
        if point == rr.RecoveryPoint.MERGE_RECORDED:
            intent = state.merge_intent
            if worktree_dir.exists() and not git_ops.candidate_checkout_owned(
                    self.repo_path, worktree_dir, branch, registered_candidates(state)):
                return stop("unowned_checkout", candidate_ref=ref)
            async with self._merge_lock:
                try:
                    proof = git_ops.read_merge_facts(self.repo_path, intent)
                except GitError as exc:
                    return stop("merge_unknown", error=str(exc)[:300])
                if proof is None:
                    return stop("merge_not_applied")
                # The same observations record_merge_intent accepted for this unchanged ledger.
                last = next((r for r in reversed(state.current_rounds) if r.billing_status == "charged"), None)
                progress = rr.ProgressFacts(state.candidate, (spec.verify_cmd,) if spec.verify_cmd else (),
                                            state.gate_suite, (), (),
                                            last.output_candidate if last and last.issue_ids else None)
                task = self.store.get_task(node.run_id, spec.id)
                try:
                    self.store.complete_task(
                        node.run_id, milestone_id, spec.id, actor=task["current_role"] or "engine",
                        message=f"Task {spec.id} merge reconciled after restart",
                        duration_sec=time.monotonic() - start_time, self_heals=task["self_heal_count"],
                        rejects=state.valid_rejects, escalated=rr.ReviewSource.TAKEOVER in state.duty.sources,
                        summary=state.reviews[-1].review.summary if state.reviews else "",
                        commit_sha=proof.result_sha, merge_base_sha=intent.target_before,
                        verified_state=state, facts=progress,
                    )
                except SchemaValidationError as exc:
                    return stop("merge_unverified", error=str(exc)[:300])
            # The caller's cleanup removes the checkout of a PASSED task; the candidate ref keeps the commit.
            return True
        if not git_ops.candidate_checkout_owned(self.repo_path, worktree_dir, branch, registered_candidates(state)):
            return stop("unowned_checkout", candidate_ref=ref)
        if view.point == rr.RecoveryPoint.DISPATCH_REGISTERED:
            if not self.store.void_unstarted_task(state):
                return stop("dispatch_unconfirmed", candidate_ref=ref)
            view = self.store.read_recovery(node)
            state = view.state
        if any(d["task_id"] == spec.id for d in self.store.list_open_decisions(node.run_id)):
            return stop("pending_task_decision", candidate_ref=ref)
        if not worktree_dir.exists():
            git_ops.restore_candidate_checkout(self.repo_path, worktree_dir, branch, state.candidate, self.cfg.worktree)
        if (resolve_ref_sha(worktree_dir, "HEAD") != state.candidate.candidate_sha
                or git_ops.check_sealed_candidate(worktree_dir, state.candidate) != "refs/heads/" + branch):
            return stop("existing_candidate", candidate_ref=ref)
        if view.cycle_pending:
            state = self._open_retry_cycle(state, view.cycle)
            self.store.update_task(node.run_id, spec.id, branch_name=branch, worktree_path=str(worktree_dir))
            view = self.store.read_recovery(node)
        finish = dict(spec=spec, workdir=worktree_dir, branch=branch, milestone_id=milestone_id,
                      target=milestone_branch, overrides=overrides, actor=actor, summary="",
                      start_time=start_time, plan=plan, allowed_paths=allowed_paths)
        if view.point == rr.RecoveryPoint.REJECT_STORED:
            # The rejection, its count and the tried targets are stored; only the repair is missing.
            return await self._finish_v1_task(state, None, **finish)
        if (self._accepted_pass(state)
                or view.point in (rr.RecoveryPoint.AWAITING_REVIEW, rr.RecoveryPoint.CANDIDATE_SEALED)):
            recovered = self._recovered_review(state, spec, worktree_dir)
            if recovered:
                sample, gates = recovered
                if not state.pending and not self._accepted_pass(state) and not self.store.commit_repair(
                    node, rr.ReviewDispatch(sample.request, gates.suite), operation_id="queue/" + sample.request.review_id,
                    expected_revision=state.revision, request_id=None,
                ):
                    return stop("stale_review_dispatch")
                return await self._finish_v1_task(state, gates, **finish, resume=sample)
        return stop("existing_candidate", candidate_ref=ref)

    async def _verify_handoff_task(
        self, spec: TaskSpec, obligation: dict, candidate: rr.Candidate, workdir: Path,
    ) -> evidence.GateEvidence:
        """Use the normal candidate-bound gate path. It creates its own isolated checkout."""
        if candidate.candidate_sha != obligation["handoff_sha"]:
            raise RepairStopped("handoff_commit_missing")
        try:
            return await self.validate_candidate(candidate, workdir)
        except RepairGateFailed as exc:
            if exc.suite.environment_error:
                raise
            zero = any(evidence.receipt_payload("task", spec.id, r).get("zero_tests") for r in exc.suite.results)
            raise RepairStopped("zero_tests" if zero else "gate_failed") from exc
        except (SchemaValidationError, GitError) as exc:
            raise RepairStopped("gate_changed") from exc

    def _queue_returned_review(
        self, prior: rr.NodeState, candidate: rr.Candidate, spec: TaskSpec, workdir: Path,
        gates: evidence.GateEvidence,
    ) -> tuple[rr.NodeState, evidence.ReviewSample]:
        """Keep all earlier issues and review duty when accepting a verified replacement candidate."""
        state = self._open_retry_cycle(prior, candidate.cycle, handback=candidate)
        sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000, initial=False)
        updated = self.store.commit_repair(
            state.node, rr.ReviewDispatch(sample.request, gates.suite), operation_id="queue/" + sample.request.review_id,
            expected_revision=state.revision, request_id=None)
        if not updated:
            raise RepairStopped("stale_handoff_review")
        return updated, sample

    async def _repair_v1_task_round(
        self, node: NodeKey, workdir: Path, milestone_id: str, max_chars: int,
    ) -> evidence.ReviewSample | None:
        """Repair the stored rejection and queue its review. None means a path request now waits."""
        rid = node.run_id
        self._check_repair_control(rid)
        state = self.store.get_repair_state(node)
        if state.repairs_used >= state.repair_limit:
            self._stop_repair_budget(state, node.target_id, milestone_id)
        self.store.update_task(rid, node.target_id, status=TaskStatus.RUNNING)
        repaired = await self.run_scoped_repair(node, workdir, max_chars=max_chars,
                                                regression=self._task_regression(state))
        if isinstance(repaired, rr.ScopeRequest):
            self.store.request_repair_paths(repaired, milestone_id)
            return None
        sealed = self.store.get_repair_state(node)
        if not self.store.commit_repair(
            node, rr.ReviewDispatch(repaired.request, repaired.evidence.gate_suite),
            operation_id="queue/" + repaired.request.review_id, expected_revision=sealed.revision, request_id=None,
        ):
            raise RepairStopped("stale_review_dispatch")
        return repaired

    async def _finish_v1_task(
        self, state: rr.NodeState, gates: evidence.GateEvidence, spec: TaskSpec, workdir: Path,
        branch: str, milestone_id: str, target: str, overrides: dict[str, str],
        actor: str, summary: str, start_time: float, plan: PlanDAG, allowed_paths: list[str],
        resume: evidence.ReviewSample | None = None,
    ) -> bool:
        """Review, repair and merge a task candidate.

        ``resume`` continues a stored ledger instead of starting one: the pending review's rebuilt
        sample, or ``state`` itself with ``gates=None`` when a stored rejection still awaits its repair.
        """
        node = state.node
        rid = node.run_id
        max_chars = 256_000
        scope_policy = None
        attempted_scope = False
        sample = resume
        if resume is None and gates is None:
            sample = await self._repair_v1_task_round(node, workdir, milestone_id, max_chars)
            if sample is None:
                return False
        elif resume is None and state.review_required:
            sample = self._initial_candidate_review(state, spec, gates, workdir, max_chars)
        accepted = resume is not None and self._accepted_pass(state)
        if resume and resume.request.review_kind == "task_scope_review" and not accepted:
            attempted_scope = True
            scope_policy = self.store.effective_approval_policy_snapshot(rid)
            if not scope_policy or not any(
                    e["kind"] == "task_scope_review_requested" and e["task_id"] == spec.id
                    and (p := evidence._payload(e)).get("policy_event_id") == scope_policy.event_id
                    and p.get("candidate") == asdict(state.candidate) for e in self.store.get_events(rid, limit=-1)):
                raise RepairStopped("stale_scope_review")
        while sample and not accepted:
            self._check_repair_control(rid)
            state = self.store.get_repair_state(node)
            duty = state.duty
            cfg = self.cfg
            role = duty.reviewer(cfg.roles)
            if role is None:
                self.store.commit_repair(node, ReviewFailure(sample.request, "reviewer_unavailable", "",
                                                             unavailable=True),
                                         expected_revision=state.revision, request_id=sample.request.review_id,
                                         operation_id="missing-seat/" + sample.request.review_id)
                return False
            self.store.update_task(rid, spec.id, status=TaskStatus.REVIEWING)
            manual = diagnosis.node_models(self.store.get_events(rid, limit=-1), "task", spec.id).review_model
            verdict = await self._run_review(
                run_id=rid, reviewer_role=role, target_id=spec.id, context_title=spec.title,
                acceptance_criteria=spec.acceptance_criteria, diff_text="", workdir=workdir,
                artifact_key="review_" + sample.request.review_id, task_id=spec.id, milestone_id=milestone_id,
                overrides={**overrides, role: manual} if manual else overrides,
                preferred=() if manual else duty.scene_slot, cfg=cfg, review_sample=sample,
                policy_scope_note=build_policy_scope_note(scope_policy) if scope_policy else None,
                human_approval=self._latest_approval(rid, task_id=spec.id) if state.approval else None,
                allowed_paths=allowed_paths,
            )
            state = self.store.get_repair_state(node)
            if not state.reviews or state.reviews[-1].review.request.review_id != sample.request.review_id:
                raise RepairStopped("missing_review_result")
            if verdict.verdict == VerdictKind.PLAN_AMENDMENT:
                self.effective_approval_policy(rid)
                policy = self.store.effective_approval_policy_snapshot(rid)
                if (not attempted_scope and policy and "task_scope_amendment" not in policy.policy.gates
                        and allowed_paths and is_leaf_task(plan, milestone_id, spec.id)
                        and any(m.id == milestone_id and any(c.strip() for c in m.gate_commands)
                                for m in plan.milestones)
                        and _scope_candidate_unchanged(workdir, branch, state.candidate.candidate_sha, target,
                                                      allowed_paths)):
                    attempted_scope = True
                    scope_policy = policy
                    request = replace(sample.request, review_id=uuid.uuid4().hex,
                                      review_kind="task_scope_review", correction=0)
                    if not self.store.commit_repair(
                        node, rr.ReviewDispatch(request, state.gate_suite), expected_revision=state.revision,
                        request_id=sample.request.review_id, operation_id="scope/" + request.review_id,
                    ):
                        raise RepairStopped("stale_scope_review")
                    sample = replace(sample, request=request)
                    self.store.log_event(
                        rid, "task_scope_review_requested", task_id=spec.id, milestone_id=milestone_id,
                        payload=dict(source="policy", policy_event_id=policy.event_id, review_id=request.review_id,
                                     candidate=asdict(state.candidate)))
                    continue
                self.store.open_decision(rid, "task_scope_amendment", milestone_id, spec.id,
                                         state.candidate.candidate_sha, prompt=verdict.escalate_reason or verdict.summary)
                return False
            if verdict.verdict == VerdictKind.PASS:
                if scope_policy and (not state.reviews[-1].review.deferred_items
                                     or self.store.effective_approval_policy_snapshot(rid) != scope_policy):
                    self.store.open_decision(rid, "task_scope_amendment", milestone_id, spec.id,
                                             state.candidate.candidate_sha, prompt="Scope deferral needs confirmation")
                    return False
                break
            scope_policy = None
            sample = await self._repair_v1_task_round(node, workdir, milestone_id, max_chars)
            if sample is None:
                return False

        async with self._merge_lock:
            self._check_repair_control(rid)
            candidate = state.candidate
            commands = (spec.verify_cmd,) if spec.verify_cmd else ()
            events = self.store.get_events(rid, limit=-1)
            if any(d["task_id"] == spec.id for d in self.store.list_open_decisions(rid)):
                raise RepairStopped("pending_task_decision")
            if sample:
                sample.indexed_artifacts(events, workdir=workdir)
            elif self.store.get_repair_state(node):
                raise RepairStopped("unexpected_task_state")
            if state.gate_suite:
                validation = rr.ValidationRound(candidate, state.gate_suite.gate_suite_id, commands)
                gates = evidence.index_gate_suite(validation, events, workdir=workdir)
            facts = rr.ProgressFacts(candidate, commands, gates.suite if gates is not None else None, (), (),
                                     candidate if sample and sample.evidence.delta_present else None)
            obligation = handoff_verification(events, spec.id)
            if obligation and candidate.candidate_sha == obligation["handoff_sha"]:
                git_ops.check_sealed_candidate(workdir, candidate)
                if not self.store.complete_handoff_verification(
                        rid, spec.id, handoff_sha=candidate.candidate_sha, verify_cmd=spec.verify_cmd,
                        duration_sec=time.monotonic() - start_time, verified_state=state):
                    raise RepairStopped("stale_handoff_verification")
                return True
            ready, facts, proof, _ = await self._publish_candidate(
                state, facts, rr.MergePath.TASK, workdir, branch, target, f"feat({spec.id}): {spec.title}",
                milestone_id, overrides)
            intent = ready.merge_intent
            task = self.store.get_task(rid, spec.id)
            self.store.complete_task(
                rid, milestone_id, spec.id, actor=task["current_role"] or actor,
                message=f"Task {spec.id} merged into {target}", duration_sec=time.monotonic() - start_time,
                self_heals=task["self_heal_count"], rejects=state.valid_rejects,
                escalated=rr.ReviewSource.TAKEOVER in state.duty.sources,
                summary=state.reviews[-1].review.summary if state.reviews and (state.rounds or accepted) else summary,
                commit_sha=proof.result_sha, merge_base_sha=intent.target_before, verified_state=ready, facts=facts,
            )
            return True

    async def _execute_task(
        self,
        *,
        run_id: str,
        plan: PlanDAG,
        milestone_id: str,
        spec: TaskSpec,
        milestone_branch: str,
        overrides: dict[str, str],
        catalog: list[ModelCapability],
    ) -> bool:
        table = self._run_scene_table(run_id)
        domain = spec.domain or "backend"
        start_time = time.monotonic()
        branch_name = f"baton/{run_id[-6:]}/{spec.id.lower()}"
        worktree_dir = self._worktree_root() / run_id[-6:] / spec.id.lower()

        max_self_heal = (
            spec.max_self_heal
            if spec.max_self_heal is not None
            else self.cfg.policies.max_self_heal_attempts
        )
        max_rejects = (
            spec.max_review_rejects
            if spec.max_review_rejects is not None
            else self.cfg.policies.max_review_rejects
        )

        previous = self.store.get_task(run_id, spec.id) or {}
        approval = self._latest_approval(run_id, task_id=spec.id)
        human_approval = approval if approval and approval["source"] == "human" else None
        # Retries layer scope extensions and a note over the immutable plan entry.
        events = self.store.get_events(run_id, limit=-1)
        overlay = diagnosis.task_overlay(events, spec.id, spec.allowed_paths)
        # Read after dispatch, so it includes every choice accepted while the task was PENDING.
        node = diagnosis.node_models(events, "task", spec.id)
        escalated_in_retry = False
        step_up_target: tuple[str, str] | None = None
        if overlay.retry_model:
            # A later role escalation clears any step-up made for the previous role. Only this
            # task's own retry starts its cycle; a sibling's retry does not truncate it.
            cycle_start = diagnosis.node_retry(events, "task", spec.id)[0]
            for event in takewhile(lambda event: event["id"] > cycle_start, reversed(events)):
                if event["task_id"] != spec.id:
                    continue
                if event["kind"] == "task_escalated":
                    escalated_in_retry = True
                    break
                if event["kind"] == "task_step_up" and step_up_target is None:
                    target = evidence._payload(event).get("to")
                    if isinstance(target, str):
                        provider, _, model = target.partition(":")
                        if provider and model:
                            step_up_target = provider, model
        allowed_paths = overlay.allowed_paths
        escalated = bool(previous.get("escalated")) or escalated_in_retry
        current_role = (
            spec.escalate_role if escalated_in_retry
            else previous["current_role"] if escalated else spec.assignee_role
        )
        self_heal_count = int(previous.get("self_heal_count") or 0)
        review_reject_count = int(previous.get("review_reject_count") or 0)
        # A mechanical escalation or a scoped rework still needs a reviewer after a restart.
        review_after_escalation = escalated and any(
            event["kind"] == "task_scope_review_requested"
            or (event["kind"] == "task_escalated" and (
                json.loads(event["payload_json"]).get("reason") == "mechanical_gate_failure"
                or event["message"].endswith(" after gate failures")
            ))
            for event in events if event["task_id"] == spec.id
        )
        policy_review_attempted = False
        feedback_context = ""
        planned_task = replace(spec)
        tried_targets: set[tuple[str, str]] = set()
        repair_v1 = self.store.repair_contract(run_id) == Contract.V1
        snapshot = (rr.decode_repair_snapshot(self._repair_snapshots(run_id, catalog)["task:" + spec.id])
                    if repair_v1 else None)

        pending_step = None
        pending_escalation = None
        retain_failed_writer = False
        task_key = NodeKey(run_id, "task", spec.id)
        # Never let create_worktree reset a candidate owned by the recovery path.
        prepared = self.store.pending_task_merge(task_key) if repair_v1 and any(
            e["kind"] == "task_merge_prepared" and e["task_id"] == spec.id for e in events) else None
        stored = self.store.get_repair_state(task_key) if repair_v1 else None
        obligation = handoff_task(events, spec.id) if repair_v1 else None
        incoming = bool(obligation and (not stored or stored.cycle != obligation["retry_event_id"]))
        cycle = rr.node_cycle(events, task_key) if repair_v1 else 0
        if obligation:
            branch_name += "-handoff-" + str(obligation["retry_event_id"])
            worktree_dir = worktree_dir.with_name(f"handoff-{spec.id.lower()}-{obligation['retry_event_id']}")
        elif cycle:
            # Retain the previous checkout, including any rejected worker's unsealed draft.
            branch_name += "-retry-" + str(cycle)
            worktree_dir = worktree_dir.with_name(worktree_dir.name + "-retry-" + str(cycle))
        restart = bool(prepared or stored and not incoming)
        if repair_v1 and not restart:
            original_scene = scene_mode.scene_for(domain, spec.assignee_role) if table is not None else None
            slot = (table[original_scene]["review"] if original_scene and (
                spec.reviewer_role or original_scene.endswith("_core") and self._guided_project_size(run_id) != "small"
            ) else ())
            duty = task_review_duty(spec, manual_model=node.review_model,
                                    scene_domain=domain if slot else None, scene_slot=slot,
                                    takeover=rr.TakeoverReason.MANUAL if escalated else None)

        def schedule_step_up(feedback: str) -> bool:
            nonlocal step_up_target, feedback_context, pending_step
            # A model the user chose for this task is never stepped up, as with a lineup override.
            if (scene_id is not None or pin_honored or current_role in overrides or manual_model
                    or (snapshot and (effective_pin or overlay.retry_model and node.execute_model))):
                return False
            if snapshot:
                start = rr.RepairTarget.from_spec(current_role, *worker_target)
                frozen = next((slot for slot in snapshot.slots if slot.start == start), None)
                if not frozen or frozen.restriction == "locked":
                    return False
                auth = snapshot.authorization
                live = allocation.build_repair_routing(
                    cfg, auth, credentials_path=self.credentials_path,
                    provider_states=self._repair_provider_states(cfg, auth.seats),
                    domain=self._repair_domain(spec), tier=spec.tier, confirmed=snapshot)
                # Keep the mechanical self-heal budget. Only confirmed rungs of
                # this execution seat may precede an explicit role takeover.
                target = next(((t.provider, t.spec) for option in frozen.upgrades
                               if (t := option.target).role == current_role
                               and live.availability.get(t) == "ready"
                               and (t.provider, t.spec) not in tried_targets), None)
                if target is None:
                    return False
            else:
                for rung in count(1):
                    target = compute_step_up_target(*worker_target, cfg, catalog, attempt=rung)
                    if target is None:
                        return False
                    if target not in tried_targets:
                        break

            step_up_target = target
            feedback_context = feedback
            from_model, to_model = ":".join(worker_target), ":".join(target)
            if snapshot:
                pending_step = (from_model, to_model)
                return True
            self.store.log_event(
                run_id, "task_step_up", task_id=spec.id, milestone_id=milestone_id,
                message=f"Stepping up from {from_model} to {to_model}",
                payload={"task_id": spec.id, "from": from_model, "to": to_model, "attempt": attempt + 1},
            )
            return True

        candidate_sha: str | None = None
        scene_candidate_sha: str | None = None
        attempt = int(previous.get("attempts") or 0)
        manual_candidate = None
        created_checkout = False
        task_base = None
        try:
            if obligation:
                sha = obligation["handoff_sha"]
                if (obligation["milestone_id"] != milestone_id or _run_git(self.repo_path, [
                        "merge-base", "--is-ancestor", sha, "refs/heads/" + milestone_branch], check=False).returncode):
                    raise RepairStopped("handoff_commit_missing")
            if restart:
                # Restart, limit resume and approval continuation share this entry and its error handling.
                return await self._restart_v1_task(
                    task_key, spec, milestone_id, branch_name, worktree_dir, start_time,
                    plan=plan, milestone_branch=milestone_branch, overrides=overrides,
                    actor=current_role, allowed_paths=allowed_paths)
            async with self._merge_lock:
                if obligation:
                    if stored:
                        git_ops.check_candidate_ref(self.repo_path, stored.candidate)
                        if stored.merge_intent or rr.registered_dispatch(stored):
                            raise RepairStopped("unsettled_handoff_input")
                    if obligation["group"] == rr.HandoffGroup.VERIFY:
                        key = hashlib.sha256(f"{run_id}/{spec.id}/{obligation['retry_event_id']}/{sha}".encode()).hexdigest()
                        manual_candidate = rr.Candidate(
                            task_key, obligation["retry_event_id"], key[:32], obligation["baseline_sha"], sha,
                            _run_git(self.repo_path, ["rev-parse", sha + "^{tree}"]).stdout.strip())
                        git_ops.seal_candidate_ref(self.repo_path, manual_candidate)
                        git_ops.restore_candidate_checkout(self.repo_path, worktree_dir, branch_name, manual_candidate,
                                                           self.cfg.worktree)
                    else:
                        # Rerun every selected task from the same handoff, even after a sibling merged.
                        if worktree_dir.exists() or git_ops._branch_exists(self.repo_path, branch_name):
                            raise RepairStopped("occupied_handoff_checkout")
                        git_ops.create_fresh_branch(self.repo_path, branch_name, sha)
                        git_ops.create_takeover_worktree(self.repo_path, worktree_dir, branch_name,
                                                         worktree_settings=self.cfg.worktree)
                elif repair_v1:
                    # Never let the legacy checkout reset an unregistered, interrupted first writer.
                    if os.path.lexists(worktree_dir) or git_ops._branch_exists(self.repo_path, branch_name):
                        raise RepairStopped("unregistered_task_checkout")
                    calls = set()
                    completed_input = False
                    for event in events:
                        if event["task_id"] != spec.id or event["kind"] not in ("role_invoked", "role_completed"):
                            continue
                        payload = evidence._payload(event)
                        if payload.get("purpose") != "task_execute":
                            continue
                        if event["kind"] == "role_invoked":
                            calls.add(payload.get("call_id"))
                        else:
                            calls.discard(payload.get("call_id"))
                            if event["id"] > cycle and payload.get("status") == "ok":
                                completed_input = True
                    if calls or completed_input:
                        raise RepairStopped("unconfirmed_task_dispatch")
                    git_ops.create_fresh_branch(self.repo_path, branch_name, milestone_branch)
                    git_ops.create_takeover_worktree(self.repo_path, worktree_dir, branch_name,
                                                     worktree_settings=self.cfg.worktree)
                else:
                    create_worktree(
                        self.repo_path, worktree_dir, branch_name, start_point=milestone_branch,
                        worktree_settings=self.cfg.worktree,
                    )
                created_checkout = True
                task_base = resolve_ref_sha(worktree_dir, "HEAD") if repair_v1 else milestone_branch
                if obligation and task_base != sha:
                    raise RepairStopped("handoff_commit_missing")

            self.store.update_task(run_id, spec.id, status=TaskStatus.RUNNING, current_role=current_role,
                                   worktree_path=str(worktree_dir), branch_name=branch_name)
            if manual_candidate:
                if not spec.verify_cmd and not duty.sources and not (stored and stored.review_required):
                    raise RepairStopped("no_verification_command")
                self.store.update_task(run_id, spec.id, status=TaskStatus.GATE_CHECKING)
                gates = await self._verify_handoff_task(spec, obligation, manual_candidate, worktree_dir)
                sample = None
                if stored:
                    state, sample = self._queue_returned_review(stored, manual_candidate, spec, worktree_dir, gates)
                else:
                    state = rr.NodeState(task_key, manual_candidate.cycle, max_rejects, manual_candidate, gates.suite,
                                         duty=duty)
                return await self._finish_v1_task(
                    state, gates, spec, worktree_dir, branch_name, milestone_id, milestone_branch, overrides,
                    current_role, "Verified manual handoff", start_time, plan, allowed_paths, resume=sample)
            while True:
                attempt += 1
                candidate_sha = None
                scene_candidate_sha = None
                scene_id = scene_mode.scene_for(domain, current_role) if table is not None else None
                exec_specs: Sequence[str] = (
                    table[scene_id]["execute"] if table is not None and scene_id is not None else ()
                )
                reviewer_role = spec.reviewer_role if not escalated or review_after_escalation else None
                task_prompt = self._build_task_prompt(
                    spec, worktree_dir, feedback_context, human_approval=human_approval, overlay=overlay,
                )
                cfg = self.cfg
                dispatch_overrides = overrides
                retry_model = overlay.retry_model
                effective_pin = (_active_pin(snapshot.authorization.seats,
                                             self.store.get_events(run_id, limit=-1), spec.id)
                                 if snapshot else None)
                if snapshot and (effective_pin or node.execute_model):
                    escalated_in_retry = False
                    step_up_target = None
                # The config is reread every attempt, so a removed provider drops the user's choice here.
                manual_model = (
                    node.execute_model
                    if node.execute_model and node.execute_model.partition(":")[0] in cfg.providers else None
                )
                if (
                    retry_model and step_up_target is None and not escalated_in_retry
                    and retry_model.partition(":")[0] in cfg.providers
                ):
                    retry_role, _ = cfg.resolve_role(current_role, model_overrides={current_role: retry_model})
                    provider, model = retry_role.provider, retry_role.model
                    reason = f"Retry model selected after failure: {retry_model}."
                    pin_honored = False
                    dispatch_overrides = {**overrides, current_role: retry_model}
                    exec_specs = ()
                elif manual_model:
                    # Even a step-up restored from the events yields to the user's choice.
                    manual_role, _ = cfg.resolve_role(current_role, model_overrides={current_role: manual_model})
                    provider, model = manual_role.provider, manual_role.model
                    reason = "node model set by the user"
                    pin_honored = False
                    dispatch_overrides = {**overrides, current_role: manual_model}
                    exec_specs = ()
                else:
                    if snapshot:
                        seat = effective_pin or next((s for s in rr._execution_seats(snapshot.authorization)
                            if s.target.role == current_role and s.source != "scene" and not s.fallback), None)
                        if not seat:
                            self.store.update_task(run_id, spec.id, status=TaskStatus.FAILED,
                                                   last_error="No confirmed task execution seat")
                            return False
                        provider, model = step_up_target or (seat.target.provider, seat.target.spec)
                        reason = "Confirmed mechanical step" if step_up_target else "Confirmed task execution seat"
                        pin_honored = bool(effective_pin)
                        if pin_honored or step_up_target:
                            exec_specs = ()
                    else:
                        provider, model, reason, pin_honored = self._resolve_task_worker_model(
                            planned_task, cfg, catalog, current_role, overrides, step_up_target,
                        )
                    role = cfg.roles[current_role]
                    if current_role not in overrides and (provider, model) != (role.provider, role.model):
                        dispatch_overrides = {**overrides, current_role: ":".join((provider, model))}
                    for target_spec in exec_specs:
                        if target_spec.partition(":")[0] in cfg.providers:
                            scene_role, _ = cfg.resolve_role(current_role, model_overrides={current_role: target_spec})
                            provider, model = scene_role.provider, scene_role.model
                            reason = f"Scene {scene_id}: {target_spec}; the lineup is the fallback."
                            pin_honored = False
                            break
                worker_target = provider, model
                tried_targets.add(worker_target)
                spec.assigned_model = ":".join(worker_target)
                spec.allocation_reason = reason
                self.store.update_task(
                    run_id,
                    spec.id,
                    status=TaskStatus.RUNNING,
                    attempts=attempt,
                    current_role=current_role,
                    self_heal_count=self_heal_count,
                    review_reject_count=review_reject_count,
                    escalated=1 if escalated else 0,
                    spec_json=json.dumps(spec.to_dict(), ensure_ascii=False),
                )
                allocation_payload = {
                    "task_id": spec.id, "provider": provider, "model": model, "reason": reason,
                    "budget_profile": cfg.policies.budget_profile, "pinned": spec.pinned,
                }
                if scene_id is not None:
                    allocation_payload.update(scene=scene_id, domain=domain)
                self.store.log_event(
                    run_id, "task_allocated", task_id=spec.id, milestone_id=milestone_id,
                    message=f"Allocated {spec.id} to {spec.assigned_model}",
                    payload=allocation_payload,
                )
                res, actor = await self._invoke_role(
                    run_id=run_id,
                    role_name=current_role,
                    prompt=task_prompt,
                    workdir=worktree_dir,
                    artifact_key=f"{spec.id}_exec_{attempt}",
                    model_overrides=dispatch_overrides,
                    task_id=spec.id,
                    milestone_id=milestone_id,
                    preferred=exec_specs,
                    **({"recover_lineup_cli_errors": True} if snapshot else {}),
                )
                # A quota fallback may have actually executed this attempt on another model.
                actual_provider, _, actual_model = actor.partition(":")
                if actual_provider in cfg.providers and actual_model:
                    worker_target = actual_provider, actual_model
                    tried_targets.add(worker_target)

                if snapshot and res.status == "ok":
                    if pending_step and pending_step[1] == actor:
                        duty = duty.triggered(upgraded=True)
                        self.store.log_event(
                            run_id, "task_step_up", task_id=spec.id, milestone_id=milestone_id,
                            message=f"Stepped up from {pending_step[0]} to {actor}",
                            payload={"task_id":spec.id, "from":pending_step[0], "to":actor, "attempt":attempt})
                    if pending_escalation:
                        duty = replace(duty, takeover_reason={
                            "execution_failed": rr.TakeoverReason.EXECUTION,
                            "whitelist_violation": rr.TakeoverReason.PATH,
                            "mechanical_gate_failure": rr.TakeoverReason.GATE,
                        }[pending_escalation])
                        self.store.log_event(
                            run_id, "task_escalated", task_id=spec.id, milestone_id=milestone_id,
                            message=f"Escalated to {current_role}",
                            payload={"reason":pending_escalation,"to":actor,"attempt":attempt})
                    pending_step = pending_escalation = None
                if res.status != "ok":
                    err_msg = f"CLI execution failed ({res.status}): {res.failure_excerpt(500)}"
                    self.store.update_task(run_id, spec.id, last_error=err_msg)
                    self.store.log_event(run_id, "task_exec_error", actor=actor, task_id=spec.id, message=err_msg)
                    same_provider_billing = (
                        res.status == "rate_limited"
                        and res.quota_kind == "billing_exhausted"
                        and spec.escalate_role in cfg.roles
                        and cfg.roles[spec.escalate_role].provider == actual_provider
                    )
                    if not escalated and current_role != spec.escalate_role and not same_provider_billing:
                        escalated = True
                        current_role = spec.escalate_role
                        escalated_in_retry = True
                        step_up_target = None
                        feedback_context = f"Previous worker failed to run cleanly:\n{err_msg}"
                        if snapshot:
                            pending_escalation = "execution_failed"
                            pending_step = None
                        else:
                            self.store.log_event(
                                run_id, "task_escalated", task_id=spec.id, message=f"Escalated to {current_role}"
                            )
                        continue
                    if res.status == "rate_limited":
                        raise _ProviderQuotaExhausted(actor, res)
                    self.store.update_task(
                        run_id, spec.id, status=TaskStatus.FAILED, duration_sec=time.monotonic() - start_time
                    )
                    return False

                # 1. Path Whitelist Physical Guard
                wl = check_path_whitelist(worktree_dir, allowed_paths, base_ref=task_base)
                if not wl.ok:
                    restored_presets = restore_modified_preset_files(worktree_dir)
                    if restored_presets:
                        self.store.log_event(
                            run_id, "preset_file_modified_reverted", task_id=spec.id, milestone_id=milestone_id,
                            message=f"Restored modified preset file(s): {restored_presets}",
                            payload={"files": restored_presets},
                        )
                    revert_disallowed_files(worktree_dir, wl.violations, base_ref=task_base)
                    msg = (
                        f"Path whitelist violation! Modified forbidden file(s): {wl.violations}. "
                        f"Allowed patterns: {allowed_paths}. Forbidden files were reverted."
                    )
                    self.store.log_event(run_id, "whitelist_violation", task_id=spec.id, message=msg)
                    if self_heal_count < max_self_heal:
                        self_heal_count += 1
                        feedback_context = msg
                        continue
                    if schedule_step_up(msg):
                        continue
                    if not escalated and current_role != spec.escalate_role:
                        escalated = True
                        current_role = spec.escalate_role
                        escalated_in_retry = True
                        step_up_target = None
                        feedback_context = msg
                        if snapshot:
                            pending_escalation = "whitelist_violation"
                            pending_step = None
                        else:
                            self.store.log_event(
                                run_id, "task_escalated", task_id=spec.id, message=f"Escalated to {current_role} after whitelist violations"
                            )
                        continue
                    self.store.update_task(
                        run_id,
                        spec.id,
                        status=TaskStatus.FAILED,
                        last_error=msg,
                        duration_sec=time.monotonic() - start_time,
                    )
                    return False
                self.store.log_event(
                    run_id,
                    "task_changes",
                    task_id=spec.id,
                    milestone_id=milestone_id,
                    message=f"{len(wl.changed_files)} file(s) changed on attempt {attempt}",
                    payload={"changed_files": wl.changed_files},
                )

                # 2. Deterministic Mechanical Gate (Machine-First, LLM-Second)
                gate_res: GateSuiteResult | None = None
                gate_failure: str | None = None
                if repair_v1:
                    self._check_repair_control(run_id)
                    self.store.update_task(run_id, spec.id, status=TaskStatus.GATE_CHECKING)
                    # Even an unchanged HEAD must run its first gate on a sealed, isolated checkout.
                    try:
                        commit_worktree_changes(worktree_dir, f"baton({spec.id}): {spec.title}",
                                                base_ref=task_base, allowed_paths=allowed_paths)
                    except GitError as exc:
                        raise _TaskCommitError(str(exc)) from exc
                    candidate_sha = resolve_ref_sha(worktree_dir, "HEAD")
                    candidate = rr.Candidate(task_key, rr.node_cycle(events, task_key), uuid.uuid4().hex, task_base, candidate_sha,
                                             _run_git(worktree_dir, ["rev-parse", "HEAD^{tree}"]).stdout.strip())
                    if git_ops.check_sealed_candidate(worktree_dir, candidate) != "refs/heads/" + branch_name:
                        raise GitError("Task branch changed before validation")
                    try:
                        gates = await self.validate_candidate(candidate, worktree_dir)
                    except RepairGateFailed as exc:
                        gate_res = exc.suite
                    else:
                        sample = None
                        if incoming and stored:
                            state, sample = self._queue_returned_review(stored, candidate, spec, worktree_dir, gates)
                        else:
                            state = rr.NodeState(task_key, candidate.cycle, max_rejects, candidate, gates.suite, duty=duty)
                        return await self._finish_v1_task(
                            state, gates, spec, worktree_dir, branch_name, milestone_id, milestone_branch, overrides,
                            current_role, summarize_output_text(res.text), start_time, plan, allowed_paths, resume=sample)
                elif spec.verify_cmd and (self.cfg.policies.machine_gate_before_ai_review or approval is not None):
                    self.store.update_task(run_id, spec.id, status=TaskStatus.GATE_CHECKING)
                    gate_res = await self._run_gates(
                        run_id, "task", spec.id, [spec.verify_cmd], worktree_dir,
                        task_id=spec.id, milestone_id=milestone_id, defer_pass_receipts=True,
                    )
                if gate_res is not None:
                    if environment_error := gate_res.environment_error:
                        raise _GateEnvironmentError(gate_res.results[-1].command, environment_error)
                    if not gate_res.passed:
                        gate_text = gate_res.summary_text()
                        gate_payload: dict[str, Any] = {"command": spec.verify_cmd}
                        out_of_scope = out_of_scope_failing_tests(gate_res, worktree_dir, allowed_paths)
                        scope_diagnosis = ""
                        if out_of_scope:
                            gate_payload["out_of_scope_tests"] = out_of_scope
                            listed = ", ".join(out_of_scope)
                            scope_diagnosis = (
                                f"Failing tests live outside this task's allowed_paths: {listed}. "
                                "The plan must add them to the task's allowed_paths, "
                                "or the task must stay compatible with them.\n"
                            )
                            gate_text += (
                                f"\n\nNOTE: The failing tests are in file(s) outside this task's allowed_paths "
                                f"and cannot be edited: {listed}. Keep them passing by changing only "
                                "whitelisted files. If the task's required behavior makes that impossible, "
                                "say so explicitly in your final summary and name the test files that must be "
                                "updated, instead of retrying variations."
                            )
                        self.store.log_event(
                            run_id,
                            "mechanical_gate_caught",
                            task_id=spec.id,
                            milestone_id=milestone_id,
                            message=f"Mechanical gate failed on attempt {attempt}",
                            payload=gate_payload,
                        )
                        gate_feedback = (
                            "Mechanical verification gate FAILED. Fix the error directly without touching forbidden files:\n\n"
                            + gate_text
                        )
                        if self_heal_count < max_self_heal:
                            self_heal_count += 1
                            feedback_context = gate_feedback
                            continue
                        if schedule_step_up(gate_feedback):
                            continue
                        if not escalated and current_role != spec.escalate_role:
                            escalated = True
                            review_after_escalation = True
                            current_role = spec.escalate_role
                            escalated_in_retry = True
                            step_up_target = None
                            self_heal_count = 0
                            feedback_context = (
                                f"Worker exhausted self-heal attempts. Escalating to {current_role}.\n\n{gate_text}"
                            )
                            if snapshot:
                                pending_escalation = "mechanical_gate_failure"
                                pending_step = None
                            else:
                                self.store.log_event(
                                    run_id,
                                    "task_escalated",
                                    task_id=spec.id,
                                    milestone_id=milestone_id,
                                    message=f"Circuit breaker escalated {spec.id} to {current_role} after gate failures",
                                    payload={"reason": "mechanical_gate_failure"},
                                )
                            continue
                        gate_failure = scope_diagnosis + gate_text
                        if repair_v1 or not reviewer_role:
                            self.store.update_task(
                                run_id, spec.id, status=TaskStatus.FAILED, last_error=gate_failure[:1000],
                                duration_sec=time.monotonic() - start_time,
                            )
                            return False

                # Seal the candidate the mechanical gate just checked. Task gates still see
                # the worker's worktree before its changes are committed.
                bind_gate_receipts = gate_res is not None and gate_res.passed and bool(gate_res.results)
                try:
                    try:
                        commit_worktree_changes(worktree_dir, f"baton({spec.id}): {spec.title}",
                                                base_ref=milestone_branch, allowed_paths=allowed_paths)
                    except GitError as exc:
                        raise _TaskCommitError(str(exc)) from exc
                    if bind_gate_receipts or (gate_res is None and reviewer_role and allowed_paths):
                        candidate_sha = resolve_ref_sha(worktree_dir, "HEAD")
                finally:
                    if gate_res is not None and gate_res.passed:
                        for result in gate_res.results:
                            payload = receipt_payload("task", spec.id, result)
                            if candidate_sha is not None:
                                payload["candidate_sha"] = candidate_sha
                            outcome = "PASS" if payload["passed"] else f"FAIL (exit={payload['exit_code']})"
                            self.store.log_event(
                                run_id, "gate_receipt", task_id=spec.id, milestone_id=milestone_id, payload=payload,
                                message=f"Gate `{payload['command'][:200]}` -> {outcome}",
                            )

                # 3. Micro-Review (e.g. Codex Astra reviewing DSH output)
                scope_policy: ApprovalPolicySnapshot | None = None
                deferred_items: list[DeferredScopeItem] = []
                if reviewer_role:
                    self.store.update_task(run_id, spec.id, status=TaskStatus.REVIEWING)
                    diff_text = get_diff_against(worktree_dir, base_ref=milestone_branch)
                    # The user's reviewer replaces the lineup and scene reviewers; it never adds a review.
                    manual_review = (
                        node.review_model
                        if node.review_model and node.review_model.partition(":")[0] in cfg.providers else None
                    )
                    review = partial(
                        self._run_review,
                        run_id=run_id,
                        reviewer_role=reviewer_role,
                        target_id=spec.id,
                        context_title=f"Task {spec.id}: {spec.title}",
                        acceptance_criteria=spec.acceptance_criteria,
                        diff_text=diff_text,
                        workdir=worktree_dir,
                        overrides={**overrides, reviewer_role: manual_review} if manual_review else overrides,
                        task_id=spec.id,
                        milestone_id=milestone_id,
                        allowed_paths=allowed_paths,
                        preferred=(
                            () if manual_review
                            else table[scene_id]["review"] if table is not None and scene_id is not None else ()
                        ),
                    )
                    verdict = await review(artifact_key=f"{spec.id}_review_{attempt}", human_approval=human_approval)
                    self.store.update_task(run_id, spec.id, last_review_json=verdict.to_dict())

                    if verdict.verdict == VerdictKind.PLAN_AMENDMENT:
                        waiting_reason = verdict.escalate_reason or verdict.summary or "Task scope requires approval."
                        policy = self.store.effective_approval_policy_snapshot(run_id)
                        if policy is None:
                            self.effective_approval_policy(run_id)
                            policy = self.store.effective_approval_policy_snapshot(run_id)
                        milestone_has_gate = any(
                            milestone.id == milestone_id and any(command.strip() for command in milestone.gate_commands)
                            for milestone in plan.milestones
                        )
                        if (
                            not policy_review_attempted and policy is not None
                            and "task_scope_amendment" not in policy.policy.gates
                            and milestone_has_gate
                            and is_leaf_task(plan, milestone_id, spec.id) and allowed_paths
                            and candidate_sha is not None
                            and (gate_res is None or self.latest_gate_receipt_passed(run_id, spec.id, candidate_sha))
                            and _scope_candidate_unchanged(
                                worktree_dir, branch_name, candidate_sha, milestone_branch, allowed_paths,
                            )
                        ):
                            policy_review_attempted = True
                            review_after_escalation = True
                            scope_policy = policy
                            self.store.log_event(
                                run_id, "task_scope_review_requested", task_id=spec.id, milestone_id=milestone_id,
                                message=f"Review within the whitelist under the project approval policy v{policy.policy.version}",
                                payload={"source": "policy", "policy_event_id": policy.event_id, "candidate_sha": candidate_sha},
                            )
                            verdict = await review(
                                artifact_key=f"{spec.id}_scope_review_{attempt}",
                                policy_scope_note=build_policy_scope_note(policy),
                            )
                            self.store.update_task(run_id, spec.id, last_review_json=verdict.to_dict())
                            if verdict.verdict == VerdictKind.PASS:
                                deferred_items = _scope_deferral_items(verdict, worktree_dir, allowed_paths)
                                if not deferred_items:
                                    waiting_reason += "\nThe policy review did not establish an explicit cross-path deferral."
                                elif not _scope_candidate_unchanged(
                                    worktree_dir, branch_name, candidate_sha, milestone_branch, allowed_paths,
                                ):
                                    waiting_reason += "\nThe task candidate changed during the policy review."
                                elif "task_scope_amendment" in self.effective_approval_policy(run_id).gates:
                                    waiting_reason += "\nThe current project approval policy requires task scope approval."
                                else:
                                    waiting_reason = ""
                            elif verdict.verdict == VerdictKind.PLAN_AMENDMENT:
                                second_reason = verdict.escalate_reason or verdict.summary
                                if second_reason and second_reason != waiting_reason:
                                    waiting_reason += f"\n{second_reason}"
                            else:
                                waiting_reason = ""
                        if waiting_reason:
                            if not milestone_has_gate:
                                waiting_reason += f"\nA mechanical gate for milestone {milestone_id} is required to defer this scope."
                            self.store.log_event(
                                run_id, "plan_amendment_requested", actor=verdict.reviewer, task_id=spec.id,
                                milestone_id=milestone_id, message=waiting_reason,
                                payload={"decision_kind": "task_scope_amendment"},
                            )
                            self.store.open_decision(
                                run_id, "task_scope_amendment", milestone_id, spec.id,
                                candidate_sha or resolve_ref_sha(worktree_dir, "HEAD"), prompt=waiting_reason,
                                duration_sec=time.monotonic() - start_time,
                            )
                            return False

                    # A review can surface an amendment after self-heal is exhausted.
                    # Only a mechanically passing candidate may advance past a required gate.
                    if gate_failure is not None:
                        self.store.update_task(
                            run_id, spec.id, status=TaskStatus.FAILED, last_error=gate_failure[:1000],
                            duration_sec=time.monotonic() - start_time,
                        )
                        return False

                    if (verdict.verdict == VerdictKind.MINOR_FIX
                            or verdict.verdict == VerdictKind.MAJOR_REWORK and scope_policy is not None):
                        review_reject_count += 1
                        self.store.update_task(run_id, spec.id, review_reject_count=review_reject_count)
                        self.store.log_event(
                            run_id, "task_review_rejected", actor=verdict.reviewer, task_id=spec.id,
                            milestone_id=milestone_id,
                            message=f"{verdict.verdict.value} (#{review_reject_count}): {verdict.summary}",
                        )
                    if verdict.verdict == VerdictKind.PASS:
                        self.store.log_event(
                            run_id,
                            "task_review_passed",
                            actor=verdict.reviewer,
                            task_id=spec.id,
                            milestone_id=milestone_id,
                            message=verdict.summary or "PASS",
                        )
                    elif verdict.verdict == VerdictKind.MAJOR_REWORK and (
                        scope_policy is None or current_role != spec.escalate_role
                    ):
                        if current_role != spec.escalate_role:
                            escalated = True
                            current_role = spec.escalate_role
                            escalated_in_retry = True
                            step_up_target = None
                            feedback_context = (
                                "Reviewer requested MAJOR_REWORK and escalated this task:\n"
                                + json.dumps(verdict.rework_dict(), indent=2, ensure_ascii=False)
                            )
                            self.store.log_event(
                                run_id,
                                "task_escalated",
                                actor=verdict.reviewer,
                                task_id=spec.id,
                                milestone_id=milestone_id,
                                message=f"MAJOR_REWORK escalated {spec.id} to {current_role}",
                            )
                            continue
                        self.store.update_task(
                            run_id,
                            spec.id,
                            status=TaskStatus.FAILED,
                            last_error=verdict.summary,
                            duration_sec=time.monotonic() - start_time,
                        )
                        return False
                    else:
                        review_json = json.dumps(verdict.rework_dict(), indent=2, ensure_ascii=False)
                        review_feedback = (
                            f"Reviewer requested {verdict.verdict.value}. Address every blocking_issue:\n"
                            + review_json
                        )
                        if review_reject_count <= max_rejects:
                            feedback_context = review_feedback
                            continue
                        if schedule_step_up(review_feedback):
                            continue
                        # Circuit breaker -> escalate to specialist
                        if current_role != spec.escalate_role:
                            escalated = True
                            current_role = spec.escalate_role
                            escalated_in_retry = True
                            step_up_target = None
                            feedback_context = (
                                f"Worker exceeded max review rejections ({max_rejects}). "
                                "Circuit breaker escalated this task. Fix all issues cleanly:\n"
                                + review_json
                            )
                            self.store.log_event(
                                run_id,
                                "task_escalated",
                                task_id=spec.id,
                                milestone_id=milestone_id,
                                message=f"Circuit breaker escalated {spec.id} to {current_role} after {review_reject_count} rejections",
                            )
                            continue
                        self.store.update_task(
                            run_id,
                            spec.id,
                            status=TaskStatus.FAILED,
                            last_error=verdict.summary,
                            duration_sec=time.monotonic() - start_time,
                        )
                        return False
                elif (
                    table is not None and scene_id is not None and scene_id.endswith("_core")
                    and spec.reviewer_role is None and self._guided_project_size(run_id) != "small"
                    and "micro_orchestrator" in (review_cfg := self.cfg).roles and table[scene_id]["review"]
                ):
                    candidate_sha = candidate_sha or resolve_ref_sha(worktree_dir, "HEAD")
                    if candidate_sha != resolve_ref_sha(worktree_dir, f"refs/heads/{branch_name}"):
                        raise GitError(f"Task worktree HEAD is not on its task branch '{branch_name}'; refusing to merge.")
                    scene_candidate_sha = candidate_sha
                    self.store.update_task(run_id, spec.id, status=TaskStatus.REVIEWING)
                    diff_text = get_diff_against(worktree_dir, base_ref=milestone_branch, head_ref=scene_candidate_sha)
                    unresolved_reason: str | None = None
                    manual_review = (
                        node.review_model
                        if node.review_model and node.review_model.partition(":")[0] in review_cfg.providers else None
                    )
                    try:
                        verdict = await self._run_review(
                            run_id=run_id, reviewer_role="micro_orchestrator", target_id=spec.id,
                            context_title=f"Task {spec.id}: {spec.title}", acceptance_criteria=spec.acceptance_criteria,
                            diff_text=diff_text, workdir=worktree_dir, artifact_key=f"{spec.id}_scene_review_{attempt}",
                            overrides={**overrides, "micro_orchestrator": manual_review} if manual_review else overrides,
                            task_id=spec.id, milestone_id=milestone_id, allowed_paths=allowed_paths,
                            preferred=() if manual_review else table[scene_id]["review"], max_rate_limit_waits=0,
                            recover_lineup_cli_errors=True, cfg=review_cfg,
                        )
                    except _ProviderQuotaExhausted:
                        verdict = None
                        unresolved_reason = "reviewer_unavailable"
                    else:
                        self.store.update_task(run_id, spec.id, last_review_json=verdict.to_dict())
                        malformed = isinstance(verdict, _MalformedReviewVerdict)
                        if verdict.verdict == VerdictKind.PASS:
                            self.store.log_event(
                                run_id, "task_review_passed", actor=verdict.reviewer, task_id=spec.id,
                                milestone_id=milestone_id, message=verdict.summary or "PASS",
                            )
                        elif (
                            verdict.verdict in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK)
                            and not malformed and review_reject_count < max_rejects
                        ):
                            review_reject_count += 1
                            self_heal_count = 0
                            self.store.update_task(
                                run_id, spec.id, review_reject_count=review_reject_count, self_heal_count=self_heal_count,
                            )
                            self.store.log_event(
                                run_id, "task_review_rejected", actor=verdict.reviewer, task_id=spec.id,
                                milestone_id=milestone_id,
                                message=f"{verdict.verdict.value} (#{review_reject_count}): {verdict.summary}",
                            )
                            feedback_context = (
                                f"Reviewer requested {verdict.verdict.value}. Address every blocking_issue:\n"
                                + json.dumps(verdict.rework_dict(), indent=2, ensure_ascii=False)
                            )
                            continue
                        elif malformed:
                            unresolved_reason = "malformed_review"
                        elif verdict.verdict == VerdictKind.PLAN_AMENDMENT:
                            unresolved_reason = "plan_amendment"
                        else:
                            unresolved_reason = "rejects_exhausted"
                    if unresolved_reason is not None:
                        self.store.log_event(
                            run_id, "task_scene_review_unresolved", actor=verdict.reviewer if verdict else "engine",
                            task_id=spec.id, milestone_id=milestone_id,
                            message=f"Scene review left open ({unresolved_reason}); the milestone review decides",
                            payload={
                                "reason": unresolved_reason, "verdict": verdict.verdict.value if verdict else None,
                                "summary": verdict.summary if verdict else None, "review_reject_count": review_reject_count,
                            },
                        )

                # 4. Merge verified branch into milestone branch
                marked_passed = False

                def _mark_task_passed() -> None:
                    nonlocal marked_passed
                    if marked_passed:
                        return
                    scope_deferral = None
                    if scope_policy is not None and deferred_items:
                        scope_deferral = {
                            "deferral_id": uuid.uuid4().hex,
                            "milestone_id": milestone_id,
                            "source_task_id": spec.id,
                            "commit_sha": resolve_ref_sha(self.repo_path, f"refs/heads/{milestone_branch}"),
                            "policy_event_id": scope_policy.event_id,
                            "items": [item.to_dict() for item in deferred_items],
                        }
                    self.store.complete_task(
                        run_id, milestone_id, spec.id, actor=current_role,
                        message=f"Task {spec.id} merged into {milestone_branch}",
                        duration_sec=time.monotonic() - start_time, self_heals=self_heal_count,
                        rejects=review_reject_count, escalated=escalated, summary=summarize_output_text(res.text),
                        scope_deferral=scope_deferral,
                    )
                    marked_passed = True

                # A branch-based merge requires the executor's HEAD to match the task branch.
                if scene_candidate_sha is None and (
                    resolve_ref_sha(worktree_dir, "HEAD") != resolve_ref_sha(worktree_dir, f"refs/heads/{branch_name}")
                ):
                    raise GitError(f"Task worktree HEAD is not on its task branch '{branch_name}'; refusing to merge.")
                await self._merge_with_conflict_resolution(
                    run_id=run_id,
                    source_branch=branch_name,
                    target_branch=milestone_branch,
                    commit_message=f"feat({spec.id}): {spec.title}",
                    gate_commands=[spec.verify_cmd] if spec.verify_cmd else None,
                    scope_id=f"task_{spec.id}",
                    on_merged=_mark_task_passed,
                    source_sha=scene_candidate_sha,
                    legacy_scene=not repair_v1 and scene_candidate_sha is not None,
                )
                _mark_task_passed()
                return True

        except (RepairStopped, SchemaValidationError) as exc:
            retain_failed_writer = isinstance(exc, _WriterChanged)
            if repair_v1 and str(exc) in ("unconfirmed_task_dispatch", "unregistered_task_checkout",
                                          "occupied_handoff_checkout", "unsettled_handoff_input"):
                self.store.log_event(run_id, "repair_stopped", task_id=spec.id, milestone_id=milestone_id,
                                     payload=dict(reason=str(exc), cycle=cycle, target_id=spec.id))
            if obligation:
                self.store.log_event(run_id, "handoff_verification_failed", task_id=spec.id, milestone_id=milestone_id,
                                     payload={"reason": str(exc)[:128], "handoff_sha": obligation["handoff_sha"]})
            if not repair_v1:
                raise
            if isinstance(exc, RepairGateFailed) and exc.suite.environment_error:
                await self._request_gate_environment_decision(
                    run_id, _GateEnvironmentError(exc.suite.results[-1].command, exc.suite.environment_error),
                    milestone_id=milestone_id, task_id=spec.id, duration_sec=time.monotonic() - start_time)
                return False
            self.store.update_task(run_id, spec.id, status=TaskStatus.FAILED, last_error=str(exc)[:1000],
                                   duration_sec=time.monotonic() - start_time)
            return False
        except _ReviewWaiting:
            return False
        except RunLimitPause:
            current_run = self.store.get_run(run_id)
            if current_run and current_run["status"] not in (
                RunStatus.WAITING_HUMAN.value,
                RunStatus.PAUSED.value,
                RunStatus.COMPLETED.value,
                RunStatus.FAILED.value,
                RunStatus.SUPERSEDED.value,
            ):
                self.store.pause_run(run_id, summary="Run limit reached")
            return False
        except _ProviderAuthExpired as exc:
            active = self.store.get_repair_state(task_key) if repair_v1 else None
            if active:
                candidate_sha = active.candidate.candidate_sha
            else:
                self.store.update_task(run_id, spec.id, attempts=attempt - 1)
            await self._request_auth_decision(
                run_id, exc, task_id=spec.id, milestone_id=milestone_id,
                candidate_sha=candidate_sha, duration_sec=time.monotonic() - start_time,
            )
            return False
        except (MergeConflictError, _ProviderQuotaExhausted, _GateEnvironmentError) as exc:
            if isinstance(exc, _GateEnvironmentError):
                await self._request_gate_environment_decision(
                    run_id, exc, milestone_id=milestone_id, task_id=spec.id,
                    candidate_sha=candidate_sha, duration_sec=time.monotonic() - start_time,
                )
                return False
            kind: DecisionKind = "general"
            if isinstance(exc, MergeConflictError):
                kind = "merge_conflict"
                candidate_sha = scene_candidate_sha or resolve_ref_sha(worktree_dir, "HEAD")
                self.store.log_event(run_id, "git_error", task_id=spec.id, message=str(exc))
            self.effective_approval_policy(run_id)
            self.store.open_decision(
                run_id, kind, milestone_id, spec.id, candidate_sha, prompt=str(exc),
                duration_sec=time.monotonic() - start_time,
            )
            return False
        except GitError as exc:
            error_text = str(exc)
            last_error = error_text
            commit_failed_event: tuple[str, dict[str, Any]] | None = None
            if isinstance(exc, _TaskCommitError):
                patch_rel, base_sha, files, save_reason = self._save_task_commit_patch(
                    run_id=run_id,
                    task_id=spec.id,
                    attempt=attempt,
                    worktree_dir=worktree_dir,
                    milestone_branch=milestone_branch,
                )
                if patch_rel is not None:
                    last_error = f"{error_text}\nChanges saved as patch: {patch_rel}"
                    commit_failed_event = (
                        f"Commit failed; changes saved as patch {patch_rel}",
                        {
                            "patch": patch_rel,
                            "base_sha": base_sha,
                            "files": files,
                            "error": error_text[:1000],
                        },
                    )
                elif save_reason is not None:
                    commit_failed_event = (
                        "Commit failed; changes could not be saved",
                        {
                            "patch": None,
                            "base_sha": base_sha,
                            "files": files,
                            "error": error_text[:1000],
                            "reason": save_reason[:300],
                        },
                    )

            self.store.update_task(
                run_id,
                spec.id,
                status=TaskStatus.FAILED,
                last_error=last_error,
                duration_sec=time.monotonic() - start_time,
            )
            self.store.log_event(run_id, "git_error", task_id=spec.id, message=error_text)
            if commit_failed_event is not None:
                event_message, event_payload = commit_failed_event
                self.store.log_event(
                    run_id,
                    "task_commit_failed",
                    task_id=spec.id,
                    milestone_id=milestone_id,
                    message=event_message,
                    payload=event_payload,
                )
            return False
        finally:
            try:
                passed = repair_v1 and self.store.get_task(run_id, spec.id)["status"] == TaskStatus.PASSED
                clear = not repair_v1 or passed or (
                    created_checkout and not retain_failed_writer and not self.store.get_repair_state(task_key)
                    and not self.store.pending_task_merge(task_key))
                if repair_v1 and clear and created_checkout and not passed:
                    # No ledger yet: only discard a checkout that is still the exact clean input.
                    clear = (not obligation and task_base is not None and resolve_ref_sha(worktree_dir, "HEAD") == task_base
                             and _run_git(worktree_dir, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip()
                             == "refs/heads/" + branch_name and not git_ops._repair_dirty(worktree_dir)
                             and _run_git(worktree_dir, ["write-tree"]).stdout.strip()
                             == _run_git(worktree_dir, ["rev-parse", task_base + "^{tree}"]).stdout.strip())
                if repair_v1 and obligation and passed:
                    latest = self.store.get_repair_state(task_key)
                    candidates = registered_candidates(latest) if latest else (manual_candidate,) if manual_candidate else ()
                    clear = git_ops.candidate_checkout_owned(self.repo_path, worktree_dir, branch_name, candidates)
                if clear and (created_checkout or restart):
                    remove_worktree(
                        self.repo_path, worktree_dir, branch_name=branch_name,
                        worktree_settings=self.cfg.worktree,
                    )
            except (GitError, OSError) as exc:
                # A leftover process can hold the directory on Windows; the task outcome stands.
                self.store.log_event(
                    run_id, "worktree_cleanup_warning", task_id=spec.id,
                    message=f"Could not remove worktree {worktree_dir}: {(str(exc).strip().splitlines() or [''])[0]}",
                )

    def _save_task_commit_patch(
        self,
        *,
        run_id: str,
        task_id: str,
        attempt: int,
        worktree_dir: Path,
        milestone_branch: str,
    ) -> tuple[str | None, str | None, list[str], str | None]:
        """Save staged changes as a binary patch relative to ``merge-base(milestone_branch, HEAD)``."""
        base_sha: str | None = None
        files: list[str] = []
        try:
            milestone_sha = resolve_ref_sha(worktree_dir, milestone_branch)
            base_sha = _run_git(worktree_dir, ["merge-base", milestone_sha, "HEAD"]).stdout.strip()
            if not base_sha:
                raise GitError(f"Could not determine merge-base between {milestone_branch} and HEAD")

            diff_proc = _run_git_bytes(worktree_dir, ["diff", "--cached", "--binary", base_sha, "--"])

            if not diff_proc.stdout:
                _LOGGER.warning(
                    "Commit failed for task %s (%s) with an empty staged diff; skipping patch creation",
                    task_id,
                    run_id,
                )
                return None, base_sha, [], None

            files_proc = _run_git(worktree_dir, ["diff", "--cached", "--name-only", "-z", base_sha, "--"])
            files = [path for path in files_proc.stdout.split("\0") if path]

            patch_path = run_directory(self.repo_path, run_id) / "patches" / f"{task_id}-attempt{attempt}.patch"
            patch_path.parent.mkdir(parents=True, exist_ok=True)
            patch_path.write_bytes(diff_proc.stdout)
            patch_rel = patch_path.relative_to(self.repo_path).as_posix()
            return patch_rel, base_sha, files, None
        except (GitError, OSError, ValueError) as save_exc:
            _LOGGER.warning(
                "Could not save commit failure patch for task %s (%s): %s",
                task_id,
                run_id,
                save_exc,
            )
            return None, base_sha, files, str(save_exc)

    async def _integrate_milestone(
        self, active: rr.NodeState, workdir: Path, source: str, target: str, before: str,
        output: rr.Candidate, staged: rr.RepairRound | None = None,
    ) -> tuple[rr.NodeState, rr.Candidate]:
        """Preview just the current increment. Preserve the delivery base for full re-review."""
        node = active.node
        async with self._merge_lock:
            self._check_repair_control(node.run_id)
            local = (output if output.base_sha == before else
                     replace(output, candidate_id=uuid.uuid4().hex, base_sha=before))
            if active.current_rounds:
                item = replace(staged or active.current_rounds[-1], output_candidate=local)
                preview = rr.apply_round(active, item)
            else:
                preview = replace(active, candidate=local, gate_suite=None)
            ids = tuple(d["deferral_id"] for d in self.store.open_scope_deferrals(node.run_id, node.target_id))
            facts = rr.ProgressFacts(local, (), None, (), ids, local if staged else None)
            git_ops.seal_candidate_ref(self.repo_path, local)
            recorded, facts, proof, _ = await self._publish_candidate(
                preview, facts, rr.MergePath.INTERNAL, workdir, source, target,
                f"fix({node.target_id}): integrate repair", node.target_id, {}, active=active)
            intent = recorded.merge_intent
            ready = rr.prepare_merge(preview, facts, intent)
            # Squash integration changes the commit identity, never the checked tree.
            _run_git(workdir, ["update-ref", intent.source_ref, proof.result_sha, intent.source_sha])
            integrated = self._integrated_candidate(active, intent, proof.result_sha)
            git_ops.check_sealed_candidate(workdir, integrated)
            git_ops.seal_candidate_ref(self.repo_path, integrated)
            return self.store.finish_internal_merge(recorded, integrated, scoped=bool(staged),
                                                    preview=ready, facts=facts), integrated

    def _milestone_targets(self, state: rr.NodeState, events: list[dict[str, Any]]) -> tuple[rr.RepairTarget, ...]:
        """Ordinary fixes and round zero use the same authority as scoped milestone writers."""
        snapshot = rr.decode_repair_snapshot(self._repair_snapshots(state.node.run_id)["milestone:"])
        if snapshot.authorization.workspace != str(self.repo_path):
            raise RepairStopped("wrong_milestone_workspace")
        call = _RepairCall(state, snapshot, "", TaskTier.CRITICAL, (), None, None)
        route = self._repair_route(call, events, set())
        auth = route.authorization
        primary = rr._primary_seat(auth, True)
        if not primary or route.control:
            raise RepairStopped("milestone_authority_unavailable")
        seats = (primary,) if rr._locked(primary, auth.seats, True) else rr._execution_seats(auth)
        authorized = tuple(dict.fromkeys(
            seat.target for seat in seats
            if seat.target.role == "critical_executor" and _retained_repair_seat(self.cfg, seat)
        ))
        targets = tuple(t for t in authorized if route.availability.get(t) == "ready")
        if not targets:
            maximum = self.cfg.policies.max_quota_sleep_sec
            cooling = [(self.store.get_provider_cooldown(t.provider), t) for t in authorized
                       if route.availability.get(t) == "cooldown"]
            targets = tuple(t for seconds, t in sorted(cooling, key=lambda p: p[0]) if 0 <= seconds <= maximum)
        if not targets:
            raise RepairStopped("milestone_writer_unavailable")
        return targets

    async def _apply_milestone_fix(
        self, *, run_id: str, milestone: MilestoneSpec, milestone_branch: str, fix_branch: str,
        workdir: Path, fix_round: int, feedback: str, deferrals: list[dict[str, Any]], overrides: dict[str, str],
        amendment_remediation: bool, active: rr.NodeState | None = None,
    ) -> bool | evidence.ReviewSample | rr.ScopeRequest:
        if self.store.repair_contract(run_id) == Contract.V1 and (
                not active or active.node != NodeKey(run_id, "milestone", milestone.id)
                or self.store.get_repair_state(active.node) != active or active.merge_intent):
            raise RepairStopped("stale_milestone_state")
        if active and rr.repair_trigger(active):
            return await self.run_scoped_repair(active.node, workdir, max_chars=256_000,
                                                regression=self._task_regression(active),
                                                integration=(fix_branch, milestone_branch))
        round_zero = fix_round == 0
        if active and (active.unresolved or (active.pending and active.pending.kind != "amendment")
                       or amendment_remediation != bool(active.pending)
                       or round_zero and (active.pending or active.reviews or active.rounds or not deferrals)):
            raise RepairStopped("invalid_milestone_fix")
        deferral_ids = [item["deferral_id"] for item in deferrals]
        label = "Scope Deferral Integration" if round_zero else "Remediation"
        deferral_section = (
            "## Open scope deferrals\n" + json.dumps(deferrals, indent=2, ensure_ascii=False) + "\n\n"
            if deferrals else ""
        )
        retry_section = ""
        events = self.store.get_events(run_id, limit=-1)
        if not round_zero:
            current = _current_milestone_events(events, milestone.id)
            if _count_non_voided_repair_rounds(current) == 0:
                retry_section = diagnosis.milestone_retry_note(events, milestone.id)
        retry_model = diagnosis.milestone_retry_model(events, milestone.id)
        fix_model = diagnosis.node_models(events, "milestone", milestone.id).fix_model
        dispatch_config = self.cfg
        targets = ()
        if active:
            targets = self._milestone_targets(active, events)
            overrides = {**overrides, "critical_executor": targets[0].provider + ":" + targets[0].spec}
        elif retry_model and retry_model.partition(":")[0] in self.cfg.providers:
            overrides = {**overrides, "critical_executor": retry_model}
        elif fix_model and fix_model.partition(":")[0] in self.cfg.providers:
            overrides = {**overrides, "critical_executor": fix_model}
        gates_hint = "\n".join(f"- `{cmd}`" for cmd in (milestone.gate_commands or [])) or "- None"
        prompt = (
            f"# Milestone {label}: {milestone.id} — {milestone.title}\n\n"
            "Fix the blocking issues and any open scope deferrals directly in this milestone worktree. "
            "You may modify any repository path needed by the existing RFC. Add regression tests and run the gates.\n\n"
            f"{deferral_section}"
            f"{retry_section}"
            f"## Blocking Feedback\n{feedback}\n\n"
            f"## Milestone Gate Commands\n{gates_hint}\n"
        )

        # A run limit may pause before the specialist is dispatched. Claim the round only after that check.
        if run_id in self._limited_runs:
            state = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
            if state["reached"] is not None:
                await self._pause_for_limit(
                    run_id, state, role_name="critical_executor", task_id=None, milestone_id=milestone.id,
                )
        payload: dict[str, Any] = {"round": fix_round}
        if round_zero:
            payload["deferral_ids"] = deferral_ids
        elif amendment_remediation:
            payload["decision_kind"] = "milestone_amendment"
        if not active or round_zero:
            self.store.log_event(
                run_id, "scope_deferred_fix_started" if round_zero else "milestone_fix_round",
                milestone_id=milestone.id, message=f"Started milestone {label.lower()} round {fix_round}", payload=payload,
            )
        item = None
        attempt = 0

        wait_deadline = None

        def reselect(provider: str, model: str, *, waiting: bool) -> list[dict[str, Any]]:
            nonlocal wait_deadline
            self._check_repair_control(run_id)
            fresh = self.store.get_events(run_id, limit=-1)
            if (dispatch_config is not self.cfg
                    or any(e["kind"] == "failure_retried" and e["id"] > events[-1]["id"] for e in fresh)):
                raise RepairStopped("milestone_context_changed")
            target = rr.RepairTarget.from_spec("critical_executor", provider, model)
            eligible = self._milestone_targets(active, fresh)
            selected = target if target in eligible else eligible[0]
            remaining = self.store.get_provider_cooldown(selected.provider)
            if waiting or remaining > 0:
                now = time.monotonic()
                if wait_deadline is None:
                    wait_deadline = now + dispatch_config.policies.max_quota_sleep_sec
                if remaining and now + remaining > wait_deadline + 0.01:
                    raise RepairStopped("milestone_cooldown_exceeded")
            if selected != target or (not waiting and remaining > 0):
                raise _NodeModelReassigned(dispatch_config.providers[selected.provider], selected.spec)
            return fresh

        def wake(provider: str, model: str) -> None:
            reselect(provider, model, waiting=True)

        def reserve(key: str, provider: str, model: str) -> dict[str, Any]:
            nonlocal active, item, attempt, wait_deadline
            git_ops.check_sealed_candidate(workdir, active.candidate)
            if resolve_ref_sha(workdir, "refs/heads/" + milestone_branch) != active.candidate.candidate_sha:
                raise RepairStopped("milestone_moved")
            fresh = reselect(provider, model, waiting=False)
            proposed = item
            if proposed is None and not round_zero:
                proposed = rr.RepairRound(len(active.rounds) + 1, None, active.candidate, (), (),
                                          provider + ":" + model, "charged")
            call = dict(purpose="milestone_repair", call_id=uuid.uuid4().hex, artifact_key=key,
                        role="critical_executor", provider=provider, model=model, attempt=attempt + 1,
                        cycle=active.cycle, round=proposed.round if proposed else 0,
                        candidate_id=active.candidate.candidate_id, node_kind="milestone",
                        target_id=milestone.id, decision_kind="deferral" if round_zero else
                        "milestone_amendment" if amendment_remediation else "gate")
            if not self.store.register_repair_call(active, proposed, last_event=fresh[-1]["id"], payload=call,
                                                   task_id=None, milestone_id=milestone.id):
                # The transaction made no changes. Replan without carrying a phantom attempt or charge.
                now = time.monotonic()
                if wait_deadline is None:
                    wait_deadline = now + dispatch_config.policies.max_quota_sleep_sec
                if now > wait_deadline:
                    raise RepairStopped("milestone_selection_timeout")
                reselect(provider, model, waiting=False)
                raise _NodeModelReassigned(dispatch_config.providers[provider], model)
            item = proposed
            attempt += 1
            active = self.store.get_repair_state(active.node)
            return call

        outcome = "interrupted"
        fix_actor = "engine"
        try:
            fix_res, fix_actor = await self._invoke_role(
                run_id=run_id, role_name="critical_executor", prompt=prompt, workdir=workdir,
                artifact_key=f"milestone_{milestone.id}_fix_r{fix_round}", model_overrides=overrides,
                milestone_id=milestone.id, reserve_milestone=reserve if active else None,
                milestone_targets=(lambda: self._milestone_targets(active, self.store.get_events(run_id, limit=-1)))
                                  if active else None,
                milestone_wake=wake if active else None,
                recover_lineup_cli_errors=bool(active),
            )
            if fix_res.status != "ok":
                outcome = (fix_res.failure_kind if active and fix_res.failure_kind in _REPAIR_NOT_STARTED
                           else fix_res.status)
                if outcome == "rate_limited":
                    raise _ProviderQuotaExhausted(fix_actor, fix_res)
                details = fix_res.failure_excerpt(500)
                self.store.log_event(
                    run_id, "milestone_fix_error", actor=fix_actor, milestone_id=milestone.id,
                    message=f"Milestone {label.lower()} CLI failed ({outcome}): {details}",
                )
                return False

            restored_presets = restore_modified_preset_files(workdir)
            if restored_presets:
                self.store.log_event(
                    run_id, "preset_file_modified_reverted", milestone_id=milestone.id,
                    message=f"Restored modified preset file(s): {restored_presets}",
                    payload={"files": restored_presets},
                )
            message = f"fix({milestone.id}): {label.lower()} (round {fix_round})"
            commit_worktree_changes(workdir, message, base_ref=milestone_branch)

            if active:
                output = replace(active.candidate, candidate_id=uuid.uuid4().hex,
                                 candidate_sha=resolve_ref_sha(workdir, "HEAD"),
                                 tree_sha=_run_git(workdir, ["rev-parse", "HEAD^{tree}"]).stdout.strip())
                await self._integrate_milestone(active, workdir, fix_branch, milestone_branch,
                                                active.candidate.candidate_sha, output)
                outcome = "applied"
                return True

            def mark_applied() -> None:
                nonlocal outcome
                outcome = "applied"
                if not round_zero:
                    self.store.log_event(
                        run_id, "milestone_fix_applied", actor=fix_actor, milestone_id=milestone.id,
                        message=f"Applied remediation round {fix_round} onto {milestone_branch}",
                        payload={"round": fix_round},
                    )

            await self._merge_with_conflict_resolution(
                run_id=run_id, source_branch=fix_branch, target_branch=milestone_branch, commit_message=message,
                gate_commands=milestone.gate_commands, scope_id=f"milestone_{milestone.id}_fix_r{fix_round}",
                on_merged=mark_applied,
            )
            return True
        except (_ProviderAuthExpired, _GateEnvironmentError) as exc:
            outcome = "auth_expired" if isinstance(exc, _ProviderAuthExpired) else "gate_environment_error"
            raise
        finally:
            if round_zero:
                self.store.log_event(
                    run_id, "scope_deferred_fix_finished", actor=fix_actor, milestone_id=milestone.id,
                    message=f"Milestone {milestone.id} scope deferral integration {outcome}",
                    payload={"round": 0, "deferral_ids": deferral_ids, "status": outcome},
                )
            if active and attempt and item and outcome in ("auth_expired", *_REPAIR_NOT_STARTED):
                self.store.void_unstarted_milestone(active, outcome)
            elif (not active or round_zero) and outcome in ("auth_expired", "gate_environment_error"):
                reason = "authentication expired" if outcome == "auth_expired" else "a gate command could not start"
                self.store.log_event(
                    run_id, "milestone_fix_round_voided", milestone_id=milestone.id,
                    message=f"Voided milestone fix round {fix_round} after {reason}",
                    payload={"round": fix_round},
                )

    @staticmethod
    def _milestone_review_feedback(review: dict[str, Any], rfc_text: str) -> str:
        review = {k: v for k, v in review.items() if k not in ("known_limitations", "downgraded_from")}
        feedback = json.dumps(review, indent=2, ensure_ascii=False)
        if review.get("verdict") == VerdictKind.PLAN_AMENDMENT:
            return (
                "Resolve blockers within the existing RFC. Preserve its requirements and approval scope.\n\n"
                f"## Master RFC\n{rfc_text}\n\n{feedback}"
            )
        return feedback

    async def _wait_for_milestone_amendment(
        self, run_id: str, milestone_id: str, branch: str, prompt: str, *, verdict: ReviewVerdict | None = None,
    ) -> None:
        self.effective_approval_policy(run_id)
        if self.store.wait_for_milestone_amendment(
            run_id, milestone_id, prompt, review=verdict.to_dict() if verdict is not None else None,
            reviewer=verdict.reviewer if verdict is not None else "engine",
            candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{branch}"),
        ):
            await self._emit_attention(
                run_id, "waiting_human", "warning", "Human decision required", prompt,
                "Review and resolve the blocker in Studio.", milestone_id=milestone_id,
                extra={"decision_kind": "milestone_amendment"},
            )

    def _retired_gate_checkout(self, candidate: rr.Candidate, start: dict, events: list[dict]) -> bool:
        """A live or ambiguous command is never replaced. Do not delete a crash survivor."""
        key = start["gate_suite_id"]
        old = self._worktree_root() / ("gate-" + key)
        if not os.path.lexists(old):
            return True
        owner = start.get("execution_owner")
        if (not isinstance(owner, str) or not re.fullmatch(r"pid:[1-9]\d*:\d+:" + key, owner)
                or _is_lock_token_alive(owner) or old.absolute() != old.resolve()):
            return False
        git_ops.require_repair_worktree(self.repo_path, old)
        if (git_ops.check_sealed_candidate(old, candidate) != "HEAD"
                or evidence.check_gate_candidate(candidate, old) != start.get("checkout")):
            return False
        claimed = finished = False
        for event in events:
            if event["kind"] not in ("gate_command_claimed", "gate_commands_finished"):
                continue
            data = evidence._payload(event)
            if data.get("gate_suite_id") != key:
                continue
            if (data.get("execution_owner") != owner or data.get("candidate") != asdict(candidate)
                    or event["milestone_id"] != candidate.node.target_id or event["task_id"] or finished):
                return False
            if event["kind"] == "gate_commands_finished":
                if not claimed or data.get("passed") is not True:
                    return False
                finished = True
            elif data.get("index") == start.get("index"):
                claimed = True
        return not claimed or finished

    async def _recover_milestone_merge(
        self, state: rr.NodeState, spec: MilestoneSpec, workdir: Path, source: str, branch: str, dev: str,
    ) -> rr.NodeState | tuple[rr.Candidate, tuple[rr.RepairAttempt, ...], str] | None:
        """Return the reconciled state, a verified heal to resume outside the lock, or None after delivery."""
        node = state.node
        rid = node.run_id
        intent = state.merge_intent
        events = self.store.get_events(rid, limit=-1)
        ids = tuple(d["deferral_id"] for d in self.store.open_scope_deferrals(rid, spec.id))
        item = rr.registered_dispatch(state)
        applied = None
        if intent is None:
            if not item:
                return state
            if self.store.void_unstarted_milestone(state):
                return self.store.get_repair_state(node)
            # A scoped output stays registered between internal integration and gate sealing.
            last = next((e for e in reversed(events) if e["milestone_id"] == spec.id and not e["task_id"]
                         and e["kind"] == "milestone_fix_applied"), None)
            if not last or not item.issue_ids:
                raise RepairStopped("unconfirmed_milestone_dispatch")
            applied = evidence._payload(last)
            data = dict(applied.get("intent") or {})
            if not data or not applied.get("scoped"):
                raise RepairStopped("missing_internal_receipt")
            data["candidate"] = rr.Candidate(**{**data["candidate"], "node": node})
            intent = rr.MergeIntent(**{**data, "path": rr.MergePath.INTERNAL})
            if applied["intent"] != asdict(intent):
                raise RepairStopped("changed_internal_receipt")
        self._check_repair_control(rid)
        git_ops.check_candidate_ref(self.repo_path, intent.candidate)
        proof = git_ops.read_merge_facts(self.repo_path, intent)
        if not proof:
            raise RepairStopped("unconfirmed_milestone_merge")
        if intent.path == rr.MergePath.DELIVERY:
            if (intent.target_ref != "refs/heads/" + dev or not self._accepted_pass(state)
                    or intent.candidate != state.candidate):
                raise RepairStopped("stale_delivery")
            if workdir.exists() and not any(git_ops.candidate_checkout_owned(
                    self.repo_path, workdir, name, (state.candidate,)) for name in (source, branch)):
                raise RepairStopped("unowned_delivery_checkout")
            facts = rr.ProgressFacts(state.candidate, tuple(spec.gate_commands), state.gate_suite, (), ids,
                                     state.candidate)
            self.store.complete_milestone(
                rid, spec.id, review=compatibility_projection(state), reviewer=state.reviews[-1].review.reviewer,
                message=f"Reconciled Git delivery of {spec.id}", deferral_ids=ids,
                milestone_commit_sha=state.candidate.candidate_sha, verified_state=state, facts=facts)
            return None
        if (intent.path != rr.MergePath.INTERNAL or intent.source_ref != "refs/heads/" + source
                or intent.target_ref != "refs/heads/" + branch or intent.expected_tree != intent.candidate.tree_sha):
            raise RepairStopped("wrong_internal_merge")
        integrated = self._integrated_candidate(state, intent, proof.result_sha)
        if applied and applied["integrated_candidate"] != asdict(integrated):
            raise RepairStopped("changed_internal_candidate")
        if applied:
            git_ops.check_candidate_ref(self.repo_path, integrated)
        else:
            git_ops.seal_candidate_ref(self.repo_path, integrated)
        if not git_ops.candidate_checkout_owned(self.repo_path, workdir, source, (intent.candidate, integrated)):
            raise RepairStopped("unowned_integration_checkout")
        if resolve_ref_sha(self.repo_path, intent.source_ref) == intent.source_sha:
            _run_git(self.repo_path, ["update-ref", intent.source_ref, proof.result_sha, intent.source_sha])
        git_ops.restore_candidate_checkout(self.repo_path, workdir, source, integrated, self.cfg.worktree)
        scoped = bool(item and item.issue_ids)
        preview = replace(state, merge_intent=None)
        if scoped:
            rows = [p for e in events if e["kind"] == "repair_scope_checked" and e["milestone_id"] == spec.id
                    and (p := evidence._payload(e)).get("result") == "integration_ready"
                    and p.get("source_sha") == intent.source_sha and p.get("source_tree") == intent.expected_tree
                    and p.get("baseline") == asdict(rr.RepairBaseline(item.input_candidate, item.round))]
            if len(rows) != 1:
                raise RepairStopped("missing_integration_input")
            row = rows[0]
            receipt, raw = self._read_repair_receipt(row, rr.RepairBaseline(item.input_candidate, item.round))
            delta = git_ops.collect_repair_delta(workdir, receipt.baseline, integrated)
            staged = replace(item, attempts=tuple(rr.RepairAttempt(**a) for a in row["attempts"]),
                             output_candidate=intent.candidate, receipt_key=row["evidence_key"],
                             changed_paths=tuple(p for f in delta.files for p in f.paths))
        if not applied:
            if item:
                preview = rr.apply_round(preview, staged if scoped else replace(item, output_candidate=intent.candidate))
            else:
                preview = replace(preview, candidate=intent.candidate, gate_suite=None)
            facts = rr.ProgressFacts(intent.candidate, (), None, (), ids, intent.candidate if scoped else None)
            state = self.store.finish_internal_merge(state, integrated, scoped=scoped, facts=facts,
                                                     preview=rr.prepare_merge(preview, facts, intent))
        if not scoped:
            return state
        if applied:
            subsequent = [e for e in events if e["id"] > last["id"] and e["milestone_id"] == spec.id and not e["task_id"]]
            dispatches = [evidence._payload(e) for e in subsequent if e["kind"] == "role_invoked"]
            if dispatches:
                charge = next((p for p in reversed(dispatches) if p.get("self_heal")), None)
                if (not charge or any(p.get("purpose") != "milestone_repair" or p.get("round") != item.round
                        or p.get("candidate_id") != item.input_candidate.candidate_id or p.get("cycle") != state.cycle
                        for p in dispatches)):
                    raise RepairStopped("unconfirmed_milestone_dispatch")
                receipts = [evidence._payload(e) for e in subsequent if e["kind"] == "gate_receipt"
                            and evidence._payload(e).get("candidate") == asdict(integrated)]
                failure = next((evidence._payload(e) for e in reversed(subsequent) if e["kind"] == "repair_scope_checked"
                                and evidence._payload(e).get("result") == "gate_failed"), None)
                if (not receipts or receipts[-1].get("passed") is not False or not failure
                        or failure.get("candidate") != asdict(integrated) or failure.get("environment_error")
                        or failure.get("baseline") != asdict(receipt.baseline)):
                    raise RepairStopped("missing_failed_gate")
                if (charge["call_id"] not in self._voided_heal_calls(events, node)
                        and not self.store.void_repair_heal(state, charge["call_id"])):
                    raise RepairStopped("unconfirmed_milestone_heal")
                attempts = staged.attempts + tuple(
                    rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                    for p in dispatches)
                return integrated, attempts, json.dumps(receipts, ensure_ascii=False)
        suites = evidence.live_gate_suites(integrated, events)
        gates = None
        if suites:
            if len(suites) != 1:
                raise RepairStopped("ambiguous_integration_gate")
            key, start = next(iter(suites.items()))
            validation = rr.ValidationRound(integrated, key, tuple(spec.gate_commands))
            try:
                gates = evidence.index_gate_suite(validation, events, workdir=workdir, require_receipts=bool(ids))
            except evidence.IncompleteGateSuite:
                # Never append to an abandoned validation or combine receipts across rounds.
                if (not re.fullmatch(r"[0-9a-f]{32}", key)
                        or not self._retired_gate_checkout(integrated, start, events)
                        or start.get("source") != evidence.check_gate_candidate(integrated, workdir)
                        or self.store.get_repair_state(node) != state):
                    raise RepairStopped("unconfirmed_gate_interruption")
                self._check_repair_control(rid)
                self.store.log_event(rid, "gate_round_interrupted", milestone_id=spec.id,
                                     payload=dict(candidate=asdict(integrated), gate_suite_id=key))
        if gates is None:
            gates = await self.validate_candidate(integrated, workdir, require_receipts=bool(ids))
        children = tuple(child for t in spec.tasks if
                         (child := self.store.get_repair_state(NodeKey(rid, "task", t.id))))
        material, _ = self._repair_review_data(state, delta, receipt, gates, workdir, children)
        key = "repair/" + integrated.candidate_id
        path = self._runtime_dir(rid) / (key + ".json")
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(raw)
        if path.is_symlink() or path.read_bytes() != raw:
            raise RepairStopped("changed_recovery_file")
        completed = replace(staged, output_candidate=integrated, receipt_key=key)
        checked = dict(row, result="pending_review", candidate=asdict(integrated), operation_id=uuid.uuid4().hex,
                       evidence_key=key, evidence_digest=evidence.evidence_digest(material), file_count=len(delta.files),
                       block_count=sum(len(f.blocks) for f in delta.files))
        return self._seal_repair(state, completed, checked, spec.id)

    @staticmethod
    def _integrated_candidate(state: rr.NodeState, intent: rr.MergeIntent, result_sha: str) -> rr.Candidate:
        # The same durable merge has one identity even if the process stops after creating the ref.
        identity = hashlib.sha256((intent.candidate.candidate_id + "/" + result_sha).encode()).hexdigest()[:32]
        return replace(intent.candidate, candidate_id=identity, candidate_sha=result_sha,
                       base_sha=state.candidate.base_sha)

    async def _review_milestone_candidate(
        self, run_id: str, spec: MilestoneSpec, branch: str, dev: str, overrides: dict[str, str],
        workdir: Path, source: str, zero: bool,
    ) -> bool:
        node = NodeKey(run_id, "milestone", spec.id)
        if spec.gate_commands != self._repair_plan(node).gate_commands:
            raise RepairStopped("milestone_commands_changed")
        state = self.store.get_repair_state(node)
        base = resolve_ref_sha(self.repo_path, "refs/heads/" + dev)
        events = self.store.get_events(run_id, limit=-1)
        cycle = rr.node_cycle(events, node)
        retry_id, retry = diagnosis.node_retry(events, "milestone", spec.id)
        handback = retry if retry_id == cycle and retry.get("mode") == "handoff" else None
        if state:
            git_ops.check_candidate_ref(self.repo_path, state.candidate)
            if state.merge_intent or rr.registered_dispatch(state):
                async with self._merge_lock:
                    restored = await self._recover_milestone_merge(state, spec, workdir, source, branch, dev)
                if restored is None:
                    return True
                if isinstance(restored, tuple):
                    output = await self.run_scoped_repair(node, workdir, max_chars=256_000,
                                                          integration=(source, branch), _resumed_heal=restored)
                    if isinstance(output, rr.ScopeRequest):
                        self.store.request_repair_paths(output, spec.id)
                        return False
                    state = self.store.get_repair_state(node)
                else:
                    state = restored
        else:
            if workdir.exists() or git_ops._branch_exists(self.repo_path, source):
                raise RepairStopped("unregistered_milestone_checkout")
            sha = resolve_ref_sha(self.repo_path, "refs/heads/" + branch)
            candidate = rr.Candidate(node, cycle, uuid.uuid4().hex, base, sha,
                                     _run_git(self.repo_path, ["rev-parse", sha + "^{tree}"]).stdout.strip())
            state = rr.NodeState(node, cycle, self.cfg.policies.max_review_rejects, candidate)
            git_ops.seal_candidate_ref(self.repo_path, candidate)
            state = self.store.commit_repair(node, state, entry="milestone_repair", expected_revision=None,
                                             request_id=None, operation_id="start/" + candidate.candidate_id)
        if state.merge_intent or state.candidate.base_sha != base:
            raise RepairStopped("stale_milestone_base")
        if cycle != state.cycle:
            replacement = None
            if handback:
                sha = handback["handoff_sha"]
                if (handback["baseline_sha"] != state.candidate.candidate_sha
                        or resolve_ref_sha(self.repo_path, "refs/heads/" + branch) != sha
                        or not any(e["kind"] == "manual_handoff_returned" and e["milestone_id"] == spec.id
                                   and evidence._payload(e).get("handoff_sha") == sha for e in events)):
                    raise RepairStopped("stale_milestone_handoff")
                replacement = rr.Candidate(node, cycle, uuid.uuid4().hex, base, sha,
                                           _run_git(self.repo_path, ["rev-parse", sha + "^{tree}"]).stdout.strip())
            state = self._open_retry_cycle(state, cycle, handback=replacement)
        git_ops.restore_candidate_checkout(self.repo_path, workdir, source, state.candidate, self.cfg.worktree)
        deferrals = self.store.open_scope_deferrals(run_id, spec.id)
        ids = tuple(d["deferral_id"] for d in deferrals)
        zero = zero and bool(ids) and not state.current_rounds and not state.current_reviews
        while True:
            self._check_repair_control(run_id)
            state = self.store.get_repair_state(node)
            git_ops.check_sealed_candidate(workdir, state.candidate)
            if resolve_ref_sha(workdir, "refs/heads/" + branch) != state.candidate.candidate_sha:
                raise RepairStopped("milestone_moved")
            pending = state.pending
            amendment = bool(pending and pending.kind == "amendment")
            feedback = ""
            if self._accepted_pass(state):
                recovered = self._recovered_review(state, spec, workdir)
                if not recovered:
                    raise RepairStopped("unverified_milestone_pass")
                sample, gates = recovered
                candidate = state.candidate
                verdict = ReviewVerdict.from_dict(compatibility_projection(state))
                break
            if zero:
                feedback = "Integrate only the listed scope deferrals."
            elif amendment:
                approval = self._latest_approval(run_id, milestone_id=spec.id)
                if not approval or state.unresolved:
                    return False
                digest = next(evidence._payload(e)["rfc_sha256"] for e in self.store.get_events(run_id, limit=-1)
                              if e["kind"] == "repair_started" and e["milestone_id"] == spec.id and not e["task_id"])
                text = evidence.read_repair_rfc(self._runtime_dir(run_id), digest,
                                                self.store.get_run(run_id).get("rfc_snapshot_path"))
                feedback = self._milestone_review_feedback(dict(
                    verdict=VerdictKind.PLAN_AMENDMENT, summary=state.reviews[-1].review.summary, approval=approval), text)
            elif rr.repair_trigger(state):
                if state.repairs_used >= state.repair_limit:
                    self._stop_repair_budget(state, None, spec.id)
                sample = await self._apply_milestone_fix(
                    run_id=run_id, milestone=spec, milestone_branch=branch, fix_branch=source,
                    workdir=workdir, fix_round=state.repairs_used + 1, feedback="", deferrals=deferrals,
                    overrides=overrides, amendment_remediation=False, active=state)
                if isinstance(sample, rr.ScopeRequest):
                    self.store.request_repair_paths(sample, spec.id)
                    return False
                state = self.store.get_repair_state(node)
            elif ((pending and pending.kind == "review")
                  or (rr.recovery_point(state) == rr.RecoveryPoint.CANDIDATE_SEALED and state.rounds[-1].issue_ids)):
                recovered = self._recovered_review(state, spec, workdir)
                if not recovered:
                    raise RepairStopped("milestone_review_unconfirmed")
                sample, gates = recovered
            elif pending or (state.unresolved and not (
                    handback and handback["handoff_sha"] == state.candidate.candidate_sha
                    and not state.current_reviews)):
                raise RepairStopped("pending_milestone_review")
            else:
                try:
                    gates = await self.validate_candidate(state.candidate, workdir, require_receipts=bool(ids))
                except RepairGateFailed as exc:
                    if exc.suite.environment_error:
                        last = state.rounds[-1] if state.rounds else None
                        if (last and last.billing_status == "charged" and not last.issue_ids
                                and last.output_candidate == state.candidate and not state.gate_suite):
                            self.store.commit_repair(
                                node, replace(last, billing_status="voided", void_reason="gate_environment"),
                                expected_revision=state.revision, request_id=None,
                                operation_id="void-gate/" + state.candidate.candidate_id)
                        raise
                    self.store.log_event(run_id, "milestone_gate_failed", milestone_id=spec.id, message=str(exc)[:500])
                    feedback = "Milestone mechanical gate FAILED:\n" + str(exc)
                else:
                    sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000)
            if feedback:
                if not zero and state.repairs_used >= state.repair_limit:
                    self._stop_repair_budget(state, None, spec.id)
                if not await self._apply_milestone_fix(
                    run_id=run_id, milestone=spec, milestone_branch=branch, fix_branch=source,
                    workdir=workdir, fix_round=0 if zero else state.repairs_used + 1,
                    feedback=feedback, deferrals=deferrals if zero else [], overrides=overrides,
                    amendment_remediation=amendment, active=state,
                ):
                    raise RepairStopped("milestone_fix_failed")
                zero = False
                continue
            candidate = state.candidate
            if resolve_ref_sha(workdir, "refs/heads/" + branch) != candidate.candidate_sha:
                raise RepairStopped("milestone_moved")
            if not (state.pending and state.pending.kind == "review") and not self.store.commit_repair(
                node, rr.ReviewDispatch(sample.request, sample.evidence.gate_suite),
                operation_id="queue/" + sample.request.review_id, expected_revision=state.revision, request_id=None,
            ):
                raise RepairStopped("stale_review_dispatch")
            manual = diagnosis.node_models(self.store.get_events(run_id, limit=-1), "milestone", spec.id).review_model
            role = "milestone_reviewer"
            verdict = await self._run_review(
                run_id=run_id, reviewer_role=role, target_id=spec.id, context_title=spec.title,
                acceptance_criteria=[], diff_text="", workdir=workdir, artifact_key="review_" + sample.request.review_id,
                milestone_id=spec.id, overrides={**overrides, role: manual} if manual else overrides,
                review_sample=sample, pending_scope_deferrals=deferrals)
            state = self.store.get_repair_state(node)
            if not state.reviews or state.reviews[-1].review.request.review_id != sample.request.review_id:
                raise RepairStopped("missing_review_result")
            if verdict.verdict == VerdictKind.PLAN_AMENDMENT:
                self.effective_approval_policy(run_id)
                if self.store.milestone_amendment(state, verdict.escalate_reason or verdict.summary):
                    continue
                return False
            if verdict.verdict == VerdictKind.PASS:
                break

        async with self._merge_lock:
            self._check_repair_control(run_id)
            sample.indexed_artifacts(self.store.get_events(run_id, limit=-1), workdir=workdir)
            if (resolve_ref_sha(workdir, "refs/heads/" + source) != candidate.candidate_sha
                    or resolve_ref_sha(workdir, "refs/heads/" + branch) != candidate.candidate_sha):
                raise RepairStopped("changed_checkout")
            facts = rr.ProgressFacts(candidate, tuple(spec.gate_commands), sample.evidence.gate_suite, (), ids,
                                     candidate if sample.evidence.delta_present else None)
            # The integration branch owns the reviewed commit. Use a checkout attached to that exact ref.
            _run_git(workdir, ["switch", "--no-guess", branch])
            try:
                message = f"milestone({spec.id}): {spec.title}"
                ready, facts, proof, revised = await self._publish_candidate(
                    state, facts, rr.MergePath.DELIVERY, workdir, branch, dev, message, spec.id, overrides)
                verdict = revised or verdict
                self.store.complete_milestone(run_id, spec.id, review=verdict.to_dict(), reviewer=verdict.reviewer,
                                              message=message, deferral_ids=ids, milestone_commit_sha=ready.candidate.candidate_sha,
                                              verified_state=ready, facts=facts)
            finally:
                _run_git(workdir, ["switch", "--no-guess", source])
            return True

    async def _run_milestone_gate_and_review(
        self,
        *,
        run_id: str,
        milestone: MilestoneSpec,
        milestone_branch: str,
        dev_branch: str,
        rfc_text: str,
        overrides: dict[str, str],
    ) -> bool:
        max_milestone_fixes = max(0, self.cfg.policies.max_review_rejects)
        deferrals = self.store.open_scope_deferrals(run_id, milestone.id)
        deferral_ids = [item["deferral_id"] for item in deferrals]
        charged_fixes: list[dict[str, Any]] = []
        latest_retry: dict[str, Any] = {}
        latest_retry_id = 0
        scope_fix_started = scope_fix_finished = False
        for event in self.store.get_events(run_id, limit=-1):
            kind = event["kind"]
            if kind == "failure_retried" and milestone.id in (json.loads(event["payload_json"]).get("milestone_ids") or []):
                # An explicit retry of this milestone starts a fresh budget. Reopening it so selected
                # tasks can run, or retrying another node, keeps the rounds already used.
                charged_fixes.clear()
                latest_retry = json.loads(event["payload_json"])
                latest_retry_id = event["id"]
            if event["milestone_id"] != milestone.id:
                continue
            if kind == "milestone_fix_round":
                charged_fixes.append(json.loads(event["payload_json"]))
            elif kind == "milestone_fix_applied" and event["payload_json"] == "{}":
                charged_fixes.append({})  # Earlier runs recorded only applied fixes, with an empty payload.
            elif kind == "milestone_fix_round_voided":
                voided = json.loads(event["payload_json"]).get("round")
                if voided == 0:
                    scope_fix_started = scope_fix_finished = False
                elif charged_fixes and charged_fixes[-1].get("round") == voided:
                    # Fixes run sequentially, and a void is recorded before the next fix can start.
                    charged_fixes.pop()
            elif kind == "scope_deferred_fix_started":
                scope_fix_started = True
            elif kind == "scope_deferred_fix_finished":
                scope_fix_finished = True
        handoff_criteria: list[str] = []
        note = latest_retry.get("note")
        returned_by_owner = (
            latest_retry.get("mode") == "handoff" and milestone.id in (latest_retry.get("milestone_ids") or [])
        )
        if returned_by_owner and isinstance(note, str) and note.strip():
            handoff_criteria.append(f"Project owner handoff note:\n{note.strip()}")
        if returned_by_owner and latest_retry.get("verify_task_ids") is not None:
            record = next((evidence._payload(e).get("handoff_plan") for e in reversed(self.store.get_events(run_id, limit=-1))
                           if e["kind"] == "manual_handoff_returned"
                           and evidence._payload(e).get("handoff_sha") == latest_retry.get("handoff_sha")), None) or {}
            # A handed-back commit is not reviewed per task. The milestone review owns its clauses.
            for item in record.get("obligations") or []:
                if item["group"] == "verify":
                    handoff_criteria.append(
                        f"Task {item['task_id']} passed only by its gate on handed-back commit "
                        f"{record['handoff_sha'][:12]}"
                        + (" with test-only changes" if item.get("test_only") else "")
                        + f". Confirm its acceptance criteria and open issues {item['issue_ids'] or 'none'} "
                        f"against {', '.join(item['paths'])}.")
            for task_id in record.get("affected_passed_task_ids") or []:
                handoff_criteria.append(f"Task {task_id} had passed before, and the handed-back commit "
                                        f"{record['handoff_sha'][:12]} changed its files. Recheck its acceptance criteria.")
        fix_round = len(charged_fixes)
        amendment_remediation = any(fix.get("decision_kind") == "milestone_amendment" for fix in charged_fixes)
        round_zero = bool(deferrals) and not scope_fix_started and not returned_by_owner
        if deferrals and scope_fix_started and not scope_fix_finished:
            self.store.log_event(
                run_id, "scope_deferred_fix_finished", milestone_id=milestone.id,
                message=f"Milestone {milestone.id} scope deferral integration interrupted by executor restart",
                payload={"round": 0, "deferral_ids": deferral_ids, "status": "interrupted"},
            )

        approval = self._latest_approval(run_id, milestone_id=milestone.id)
        milestone_approval = approval if approval and approval["source"] == "human" else None
        pending_fix_feedback: str | None = None
        m_rows = {m["id"]: m for m in self.store.get_milestones(run_id)}
        existing_rev_raw = m_rows.get(milestone.id, {}).get("review_json")
        if existing_rev_raw and fix_round < max_milestone_fixes and not milestone_approval:
            try:
                existing_rev = json.loads(existing_rev_raw)
            except (ValueError, TypeError):
                existing_rev = None
            if (
                isinstance(existing_rev, dict) and existing_rev.get("fix_round", 0) == fix_round
                and not existing_rev.get("fix_applied")
            ):
                kind = existing_rev.get("verdict")
                if kind in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK) or (
                    kind == VerdictKind.PLAN_AMENDMENT
                    and "milestone_amendment" not in self.effective_approval_policy(run_id).gates
                ):
                    pending_fix_feedback = self._milestone_review_feedback(existing_rev, rfc_text)
                    amendment_remediation |= kind == VerdictKind.PLAN_AMENDMENT

        # An explicit retry, like a handoff, owns a new checkout. A scheduling-only
        # reopening of the parent does not change the milestone's cycle.
        suffix = ""
        if latest_retry_id and self.store.repair_contract(run_id) == Contract.V1:
            suffix = ("-h" if returned_by_owner else "-r") + str(latest_retry_id)
        fix_branch = f"baton/{run_id[-6:]}/ms-{milestone.id.lower()}" + suffix
        review_wt = self._worktree_root() / run_id[-6:] / (f"_ms_{milestone.id.lower()}" + suffix)
        while True:
            if await self._stop_if_paused(self.store.get_run(run_id)):
                return False
            if deferrals and not any(command.strip() for command in milestone.gate_commands):
                await self._wait_for_milestone_amendment(
                    run_id, milestone.id, milestone_branch,
                    f"Configure a mechanical gate for milestone {milestone.id} to verify its open scope deferrals.",
                )
                return False
            repair_v1 = self.store.repair_contract(run_id) == Contract.V1
            if not repair_v1:
                create_worktree(
                    self.repo_path, review_wt, fix_branch, milestone_branch,
                    worktree_settings=self.cfg.worktree,
                )
            try:
                if repair_v1:
                    try:
                        return await self._review_milestone_candidate(
                            run_id, milestone, milestone_branch, dev_branch, overrides, review_wt, fix_branch, round_zero)
                    except (RepairStopped, SchemaValidationError, GitError) as exc:
                        if isinstance(exc, MergeConflictError):
                            raise
                        if isinstance(exc, RepairGateFailed) and exc.suite.environment_error:
                            raise _GateEnvironmentError(exc.suite.results[-1].command, exc.suite.environment_error) from exc
                        self.store.log_event(run_id, "milestone_blocked", milestone_id=milestone.id, message=str(exc)[:500])
                        if not self.store.list_open_decisions(run_id):
                            self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                        return False
                if round_zero or pending_fix_feedback:
                    if not round_zero:
                        fix_round += 1
                    applied = await self._apply_milestone_fix(
                        run_id=run_id, milestone=milestone, milestone_branch=milestone_branch, fix_branch=fix_branch,
                        workdir=review_wt, fix_round=0 if round_zero else fix_round,
                        feedback=pending_fix_feedback or "Implement and verify every open scope deferral.",
                        deferrals=deferrals, overrides=overrides, amendment_remediation=amendment_remediation,
                    )
                    if not applied and not round_zero and not amendment_remediation:
                        self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                        return False
                    round_zero = False
                    pending_fix_feedback = None
                    # Gate and review a fresh checkout of the integrated commit.
                    continue

                candidate_sha = resolve_ref_sha(review_wt, "HEAD") if deferrals else None
                gate = (
                    await self._run_gates(
                        run_id, "milestone", milestone.id, milestone.gate_commands, review_wt,
                        milestone_id=milestone.id,
                    )
                    if milestone.gate_commands else GateSuiteResult(passed=True, results=[])
                )
                if environment_error := gate.environment_error:
                    raise _GateEnvironmentError(gate.results[-1].command, environment_error)
                gate_report = gate.summary_text() or "No milestone gate commands were executed."
                scope_gate_passed = bool(gate.results) and all(result.exit_code == 0 for result in gate.results)
                if not gate.passed or (deferrals and not scope_gate_passed):
                    self.store.log_event(
                        run_id, "milestone_gate_failed", milestone_id=milestone.id, message=gate_report[:500],
                    )
                    if deferrals and not gate.results:
                        await self._wait_for_milestone_amendment(
                            run_id, milestone.id, milestone_branch,
                            f"Milestone {milestone.id} needs mechanical gate results to verify its open scope deferrals.\n"
                            f"{gate_report}",
                        )
                        return False
                    if fix_round < max_milestone_fixes:
                        pending_fix_feedback = f"Milestone mechanical gate FAILED:\n{gate_report}"
                        continue
                    if amendment_remediation:
                        await self._wait_for_milestone_amendment(
                            run_id, milestone.id, milestone_branch,
                            f"Milestone {milestone.id} exhausted amendment remediation. Gate result:\n{gate_report}",
                        )
                    else:
                        self.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
                    return False

                diff_text = get_diff_against(self.repo_path, base_ref=dev_branch, head_ref=milestone_branch)
                # Reread before every review: a choice made after a rejection applies to the next review.
                review_model = diagnosis.node_models(
                    self.store.get_events(run_id, limit=-1), "milestone", milestone.id,
                ).review_model
                if review_model and review_model.partition(":")[0] in self.cfg.providers:
                    review_overrides = {**overrides, milestone.reviewer_role: review_model}
                else:
                    review_overrides = overrides
                verdict = await self._run_review(
                    run_id=run_id,
                    reviewer_role=milestone.reviewer_role,
                    target_id=milestone.id,
                    context_title=f"Milestone {milestone.id}: {milestone.title}",
                    acceptance_criteria=[
                        "Matches Master RFC architecture and boundaries",
                        "All milestone mechanical gates passed",
                        f"Gate summary:\n{gate_report}",
                        f"Master RFC excerpt:\n{rfc_text[:3000]}",
                        *(
                            [f"RFC concurrency boundaries and known limitations (authoritative):\n{boundaries}"]
                            if (boundaries := extract_boundary_sections(rfc_text)) else []
                        ),
                        *handoff_criteria,
                    ],
                    diff_text=diff_text,
                    workdir=review_wt,
                    artifact_key=f"milestone_{milestone.id}_review_r{fix_round}",
                    overrides=review_overrides,
                    milestone_id=milestone.id,
                    human_approval=milestone_approval,
                    pending_scope_deferrals=deferrals,
                )
                handoff_criteria.clear()

                if await self._stop_if_paused(self.store.get_run(run_id)):
                    return False
                if verdict.verdict == VerdictKind.PASS and candidate_sha and (
                    resolve_ref_sha(self.repo_path, f"refs/heads/{milestone_branch}") != candidate_sha
                    or resolve_ref_sha(review_wt, "HEAD") != candidate_sha
                    or _run_git(review_wt, ["diff", "--quiet", "HEAD", "--"], check=False).returncode != 0
                ):
                    verdict = replace(
                        verdict, verdict=VerdictKind.MINOR_FIX,
                        summary="The milestone candidate changed during gate or review. Verify the integrated commit again.",
                    )
                if verdict.verdict == VerdictKind.PASS:
                    milestone_commit_sha = candidate_sha or resolve_ref_sha(
                        self.repo_path, f"refs/heads/{milestone_branch}",
                    )
                    await self._merge_with_conflict_resolution(
                        run_id=run_id,
                        source_branch=milestone_branch,
                        target_branch=dev_branch,
                        commit_message=f"milestone({milestone.id}): {milestone.title}",
                        gate_commands=milestone.gate_commands,
                        scope_id=f"milestone_{milestone.id}",
                    )
                    review = verdict.to_dict()
                    if deferral_ids:
                        review["resolved_deferral_ids"] = deferral_ids
                    self.store.complete_milestone(
                        run_id, milestone.id, review=review, reviewer=verdict.reviewer,
                        message=f"Milestone {milestone.id} merged into {dev_branch}", deferral_ids=deferral_ids,
                        milestone_commit_sha=milestone_commit_sha,
                    )
                    return True

                amendment_requested = verdict.verdict == VerdictKind.PLAN_AMENDMENT
                requires_approval = (
                    amendment_requested and "milestone_amendment" in self.effective_approval_policy(run_id).gates
                )
                amendment_remediation |= amendment_requested
                can_fix = fix_round < max_milestone_fixes
                if requires_approval or (amendment_remediation and not can_fix):
                    reason = "reviewer requested PLAN_AMENDMENT" if amendment_requested else "exhausted amendment remediation"
                    await self._wait_for_milestone_amendment(
                        run_id, milestone.id, milestone_branch,
                        f"Milestone {milestone.id} {reason}: {verdict.summary}", verdict=verdict,
                    )
                    return False

                review = {**verdict.to_dict(), "fix_round": fix_round}
                self.store.update_milestone(
                    run_id, milestone.id, TaskStatus.RUNNING if can_fix else TaskStatus.FAILED, review_json=review,
                )
                self.store.log_event(
                    run_id,
                    "milestone_rejected",
                    actor=verdict.reviewer,
                    milestone_id=milestone.id,
                    message=verdict.summary,
                )
                if can_fix:
                    pending_fix_feedback = self._milestone_review_feedback(review, rfc_text)
                    continue
                return False
            except (MergeConflictError, _ProviderQuotaExhausted, _GateEnvironmentError) as exc:
                if await self._stop_if_paused(self.store.get_run(run_id)):
                    return False
                if isinstance(exc, _ProviderAuthExpired):
                    await self._request_auth_decision(
                        run_id, exc, milestone_id=milestone.id,
                        candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{milestone_branch}"),
                    )
                    return False
                if isinstance(exc, _GateEnvironmentError):
                    await self._request_gate_environment_decision(
                        run_id, exc, milestone_id=milestone.id,
                        candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{milestone_branch}"),
                    )
                    return False
                conflict = isinstance(exc, MergeConflictError)
                branch = exc.source_branch if conflict else milestone_branch
                await self._request_human_decision(
                    run_id, milestone.id, str(exc), kind="merge_conflict" if conflict else "general",
                    candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{branch}"),
                )
                return False
            finally:
                try:
                    # Leave interrupted, unregistered or dirty checkouts for reconciliation.
                    state = self.store.get_repair_state(NodeKey(run_id, "milestone", milestone.id)) if repair_v1 else None
                    if not repair_v1 or (state and self._accepted_pass(state) and state.merge_intent
                            and state.merge_intent.path == rr.MergePath.DELIVERY
                            and any(m["id"] == milestone.id and m["status"] == TaskStatus.PASSED
                                    for m in self.store.get_milestones(run_id))
                            and git_ops.candidate_checkout_owned(self.repo_path, review_wt, fix_branch,
                                                                (state.candidate,))):
                        remove_worktree(
                            self.repo_path, review_wt, branch_name=fix_branch,
                            worktree_settings=self.cfg.worktree,
                        )
                except (GitError, OSError) as exc:
                    # A leftover process can hold the directory on Windows; the milestone outcome stands.
                    self.store.log_event(
                        run_id, "worktree_cleanup_warning", milestone_id=milestone.id,
                        message=f"Could not remove worktree {review_wt}: {(str(exc).strip().splitlines() or [''])[0]}",
                    )

    @staticmethod
    def _review_workspace(workdir: Path, tree_sha: str) -> str:
        tree = _run_git(workdir, ["rev-parse", "HEAD^{tree}"]).stdout.strip()
        try:
            git_ops.repair_checkout(workdir)
            dirty = git_ops._repair_dirty(workdir)
        except GitError as exc:
            raise SchemaValidationError("Review candidate changed in index or working tree") from exc
        if tree != tree_sha or dirty or _run_git(workdir, ["write-tree"]).stdout.strip() != tree_sha:
            raise SchemaValidationError("Review candidate changed in index or working tree")
        return _run_git(workdir, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip()

    def _review_template(
        self, node: NodeKey, cfg: BatonConfig, reviewer_role: str, instructions: str | None = None,
    ) -> tuple[str, str]:
        role = cfg.roles.get(reviewer_role)
        if role is None or reviewer_role in ("critical_executor", "bulk_worker", "tactical_planner"):
            raise _ReviewerUnavailable(reviewer_role, CLIResult("error", 2, "", "Invalid review role", 0, []), category="invalid_review_role")
        template = f"prompts/repair_v1_{node.node_kind}_review.md"
        if instructions is None:
            instructions = self._load_prompt_template(replace(role, prompt_file=template))
        if not instructions.strip():
            raise ValueError(f"Missing or empty review template: {template}")
        return template, instructions

    def _review_history(self, request: ReviewRequest, *, include_skipped: bool = False) -> tuple[dict[str, Any], ...]:
        candidate = request.candidate
        node = candidate.node
        binding = dict(node_kind=node.node_kind, target_id=node.target_id, cycle=candidate.cycle,
                       candidate_id=candidate.candidate_id, review_id=request.review_id,
                       review_kind=request.review_kind)
        history = []
        logins = {}
        for event in self.store.get_events(node.run_id, limit=-1):
            if event["kind"] == "role_completed" or (include_skipped and event["kind"] == "review_target_skipped"):
                payload = json.loads(event["payload_json"])
                if all(payload.get(k) == v for k, v in binding.items()):
                    if event["kind"] == "review_target_skipped":
                        payload.update(status="skipped", failure_kind=payload["reason"])
                    history.append(payload)
            elif event["kind"] in ("waiting_human_decision", "human_decision"):
                decision = json.loads(event["payload_json"])
                key = decision.get("decision_id")
                if (not key or decision.get("decision_kind") != "general"
                        or decision.get("candidate_sha") != candidate.candidate_sha
                        or event["task_id"] != (node.target_id if node.node_kind == "task" else None)
                        or (node.node_kind == "milestone" and event["milestone_id"] != node.target_id)):
                    continue
                if event["kind"] == "waiting_human_decision":
                    if decision.get("reason") == "auth_expired" and decision.get("review_id") == request.review_id:
                        for call in history:
                            if call["status"] == "auth_failed" and all(
                                    decision.get(k) == call[k] for k in ("call_id", "provider", "model")):
                                logins[key] = call
                elif key in logins and decision.get("decision") == "approve" and decision.get("source") == "human":
                    current = self.store.get_repair_state(node)
                    binding = current.approval if current else None
                    if (binding and binding.decision_id == key and binding.candidate == candidate
                            and binding.purpose == rr.ApprovalPurpose.REVIEW_AUTH
                            and self.store.read_approval(binding)):
                        logins[key]["login_approved"] = True
        return tuple(history)

    def _saved_review_template(self, run_id: str, call: dict[str, Any]) -> str:
        key = call["artifact_key"]
        if re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            path = self._runtime_dir(run_id) / "prompts" / f"{key}.template"
            try:
                saved = path.read_bytes()
                if hashlib.sha256(saved).hexdigest() == call.get("template_sha256"):
                    return saved.decode("utf-8")
            except (FileNotFoundError, UnicodeDecodeError):
                pass
        raise _ReviewerUnavailable(call["role"], CLIResult("error", 2, "", "Missing original instructions", 0, []), category="review_instructions_missing")

    async def _invoke_review_call(
        self, *, request: ReviewRequest, reviewer_role: str, prompt: str, workdir: Path,
        artifact_key: str, overrides: dict[str, str], milestone_id: str | None = None,
        preferred: Sequence[str] = (), max_rate_limit_waits: int = 4, cfg: BatonConfig | None = None,
        instructions: str | None = None,
        context_hash: str | None = None,
    ) -> tuple[CLIResult, str]:
        """Dispatch a persisted v1 request. Return raw output and the actual target for validation.

        Persist a correction with commit_repair(ReviewDispatch(...)) before calling again.
        Scene preferences come from the review seat, never the execution lineup.
        """
        node = request.candidate.node
        if self.store.repair_contract(node.run_id) != Contract.V1:
            raise SchemaValidationError("Expected a v1 review request")
        cfg = cfg or self.cfg
        if node.node_kind == "milestone":
            milestone_id = node.target_id
            purpose = "milestone_review"
        else:
            purpose = ("task_scope_review" if request.review_kind in ("scope", "scope_review", "task_scope_review")
                       else "task_review")
        state = self.store.get_repair_state(node)
        if not state or state.pending != Pending("review", request):
            raise SchemaValidationError("Stale review request")
        prior = self._review_history(request)
        if context_hash is None:
            context_hash = hashlib.sha256(prompt.encode()).hexdigest()
        if prior:
            original = prior[0]
            if (not original.get("lineup") or original.get("context_hash") != context_hash
                    or original["role"] != reviewer_role):
                raise _ReviewerUnavailable(reviewer_role, CLIResult("error", 2, "", "Review context changed", 0, []), category="review_context_changed")
            lineup = tuple(original["lineup"])
            instructions = self._saved_review_template(node.run_id, prior[-1])
            if any(c["status"] == "ok" and c["correction"] == request.correction for c in prior):
                raise SchemaValidationError("Review already dispatched or awaiting result processing")
        else:
            try:
                role, _ = cfg.resolve_role(reviewer_role, model_overrides=overrides)
            except KeyError:
                role = cfg.roles[reviewer_role]
            seats = []
            for spec in preferred:
                if spec.partition(":")[0] in cfg.providers:
                    target, provider = cfg.resolve_role(reviewer_role, model_overrides={reviewer_role: spec})
                    if provider:
                        seats.append(f"{provider.name}:{target.model}")
            override = overrides.get(reviewer_role, "").strip()
            seats.append(override if ":" in override and override.partition(":")[0] not in cfg.providers
                         else f"{role.provider}:{role.model}")
            seats.extend(f"{fb.provider}:{fb.model}" for fb in role.fallback if fb.provider in cfg.providers)
            lineup = tuple(dict.fromkeys(seats))
        template, instructions = self._review_template(node, cfg, reviewer_role, instructions)
        res, actor = await self._invoke_role(
            node.run_id, reviewer_role, prompt, workdir, artifact_key, overrides,
            task_id=node.target_id if node.node_kind == "task" else None, milestone_id=milestone_id,
            preferred=preferred, max_rate_limit_waits=max_rate_limit_waits, recover_lineup_cli_errors=True,
            cfg=cfg, review_call=_ReviewCall(request, purpose, template, instructions, context_hash, lineup, prior),
        )
        if res.status == "rate_limited":
            raise _ProviderQuotaExhausted(actor, res)
        if res.status != "ok":
            raise _ReviewerUnavailable(actor, res)
        return res, actor

    async def _run_v1_review(
        self, sample: evidence.ReviewSample, *, reviewer_role: str, workdir: Path, artifact_key: str,
        overrides: dict[str, str], milestone_id: str | None, preferred: Sequence[str],
        max_rate_limit_waits: int | None, cfg: BatonConfig, approvals: tuple[str, ...],
        pending_scope_deferrals: list[dict[str, Any]] | None, allowed_paths: list[str] | None,
    ) -> ReviewVerdict:
        request = sample.request
        candidate = request.candidate
        node = candidate.node
        run_id = node.run_id
        milestone = node.node_kind == "milestone"
        scope = request.review_kind in ("scope", "scope_review", "task_scope_review")
        state = self.store.get_repair_state(node)
        if (not state or state.pending != Pending("review", request)
                or sample.evidence.refs != request.evidence or sample.evidence.candidate != candidate):
            raise SchemaValidationError("Stale review sample")
        children = ()
        deferrals = ()
        if milestone:
            tasks = self.store.get_tasks(run_id, node.target_id)
            if not isinstance(sample.spec, MilestoneSpec) or {t["id"] for t in tasks} != {
                    task.id for task in sample.spec.tasks}:
                raise SchemaValidationError("Incomplete milestone plan")
            existing = []
            for task in tasks:
                child = self.store.get_repair_state(NodeKey(run_id, "task", task["id"]))
                if child is not None:
                    existing.append(child)
                elif (task["reviewer_role"] is not None or task["status"] != TaskStatus.PASSED
                      or task["last_review_json"]):
                    raise SchemaValidationError("Missing milestone child state")
            children = tuple(existing)
            deferrals = tuple(self.store.open_scope_deferrals(run_id, node.target_id))
        ids = tuple(item["deferral_id"] for item in deferrals)
        if pending_scope_deferrals is not None and tuple(pending_scope_deferrals) != deferrals:
            raise SchemaValidationError("Stale scope deferrals")
        if ids and not sample.evidence.receipts:
            raise SchemaValidationError("Scope deferrals require milestone receipts")
        if milestone:
            plan = next((m for m in self.store.get_milestones(run_id) if m["id"] == node.target_id), None)
            matches = plan and json.loads(plan["gate_commands_json"]) == sample.spec.gate_commands
        else:
            task = self.store.get_task(run_id, node.target_id)
            matches = (task and isinstance(sample.spec, TaskSpec)
                       and (json.loads(task["spec_json"]).get("verify_cmd") or None) == (sample.spec.verify_cmd or None))
        if not matches:
            raise SchemaValidationError("Review commands differ from registered plan")
        # A reviewer cannot add or omit criteria by supplying a modified sample.
        registered = {row["id"]: json.loads(row["spec_json"]) for row in (tasks if milestone else [task])}
        specs = sample.spec.tasks if milestone else [sample.spec]
        if len(specs) != len(registered) or any(
            spec.id not in registered
            or spec.acceptance_criteria != registered[spec.id].get("acceptance_criteria", [])
            for spec in specs
        ):
            raise SchemaValidationError("Review criteria differ from registered plan")
        events = self.store.get_events(run_id, limit=-1)
        frozen = self.store.get_run(run_id).get("rfc_snapshot_path")
        run_dir = self._runtime_dir(run_id)
        recorded = evidence.run_snapshot_path(run_dir, frozen)
        if recorded is None or (sample.recorded and evidence.run_snapshot_path(run_dir, sample.recorded) != recorded):
            raise SchemaValidationError("Review RFC differs from registered snapshot")
        digests = {evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
        if digests != {sample.expected_hash}:
            raise SchemaValidationError("RFC snapshot no longer matches the original review input")
        # The run owns the confirmed commands and the effective write scope.
        # An input sample can neither change a binding nor make an allowed file deferrable.
        bindings = tuple(
            CriterionBinding(f"AC-{index}", index, text, item["gate_commands"], item["source"], True)
            for (index, text), item in evidence._confirmed_bindings(events).items()
        )

        def registered_scope(spec: TaskSpec) -> TaskSpec:
            spec = TaskSpec.from_dict(registered[spec.id])
            paths = diagnosis.effective_allowed_paths(spec.allowed_paths, events, spec.id)
            if not milestone and allowed_paths is not None and paths:
                paths = list(dict.fromkeys([*paths, *allowed_paths]))
            return replace(spec, allowed_paths=paths)

        review_spec = (replace(sample.spec, title=plan["title"], tasks=[registered_scope(t) for t in specs])
                       if milestone else registered_scope(sample.spec))
        sample = replace(sample, recorded=str(recorded), bindings=bindings, spec=review_spec)
        selected = select_required_issues(state, sample.evidence, sample.impacts, children, sample.bindings)
        if (request.required_issue_ids, request.reused) != (selected.required_issue_ids, selected.reused):
            raise SchemaValidationError("Stale required issues or reuse evidence")
        if (state.rounds and state.rounds[-1].output_candidate == candidate
                and (key := state.rounds[-1].receipt_key) and key.startswith("repair/")):
            if not any(e["kind"] == "repair_scope_checked" and evidence._payload(e).get("evidence_key") == key
                       and evidence._payload(e).get("result") == "pending_review"
                       and evidence._payload(e).get("candidate") == asdict(candidate) for e in events):
                raise SchemaValidationError("Missing sealed repair evidence")
            git_ops.check_sealed_candidate(workdir, candidate)
        approvals = tuple(dict.fromkeys((*sample.approvals, *approvals)))
        artifacts = sample.indexed_artifacts(events, workdir=workdir)
        handoffs = handoff_reviews(events, node.target_id) if milestone else []
        for item in handoffs:
            if item["group"] == "integration":
                item["acceptance_criteria"] = [i.finding.criterion for i in state.issues if i.id in item["issue_ids"]]
                if not item["acceptance_criteria"]:
                    raise SchemaValidationError("Missing milestone integration obligation")
            else:
                if item["task_id"] not in registered:
                    raise SchemaValidationError("Unknown handoff task")
                item["acceptance_criteria"] = registered[item["task_id"]].get("acceptance_criteria", [])
            _run_git(workdir, ["merge-base", "--is-ancestor", item["handoff_sha"], candidate.candidate_sha])
            item["manual_delta"] = _run_git(workdir, [
                "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--binary",
                item["baseline_sha"], item["handoff_sha"], "--", *item["paths"]]).stdout
        instructions = None
        history = self._review_history(request)
        purpose = "milestone" if milestone else "rereview" if state.issues else "initial"
        for _ in range(request.correction, 2):
            self._check_dispatch_pause(run_id)
            try:
                if history:
                    instructions = self._saved_review_template(run_id, history[-1])
                if request.correction and instructions is None:
                    raise _ReviewerUnavailable(reviewer_role, CLIResult("error", 2, "", "Missing original instructions", 0, []), category="review_instructions_missing")
                _, instructions = self._review_template(node, cfg, reviewer_role, instructions)
                material = evidence.build_repair_material(
                    "correction" if request.correction else purpose, run_dir=self._runtime_dir(run_id),
                    expected_hash=sample.expected_hash, recorded=sample.recorded, state=state, spec=sample.spec,
                    evidence=sample.evidence, artifacts=artifacts, tasks=children,
                    max_chars=sample.max_chars - len(instructions.strip()) - len("\n\n---\n\n"),
                    bindings=sample.bindings, impacts=sample.impacts, known_limitations=sample.known_limitations,
                    approvals=approvals, deferrals=deferrals, handoffs=tuple(handoffs),
                    correction_errors=(state.correction_error,) if request.correction else (),
                )
                result, actor = await self._invoke_review_call(
                    request=request, reviewer_role=reviewer_role, prompt=material.content, workdir=workdir,
                    instructions=instructions, context_hash=material.context_hash,
                    artifact_key=artifact_key, overrides=overrides, milestone_id=milestone_id, preferred=preferred,
                    max_rate_limit_waits=4 if max_rate_limit_waits is None else max_rate_limit_waits, cfg=cfg,
                )
            except _ProviderAuthExpired:
                raise
            except evidence.MaterialNeedsSplit as exc:
                change = ReviewFailure(request, str(exc), "", unavailable=True, needs_split=True)
                operation = uuid.uuid4().hex
            except _ProviderQuotaExhausted as exc:
                # Only report seat identifiers and engine categories, never provider output.
                attempts = []
                for call in self._review_history(request, include_skipped=True):
                    if call["correction"] != request.correction:
                        continue
                    seat = f"{call['provider']}:{call['model']}"
                    category = call["failure_kind"] or call["status"]
                    if re.fullmatch(r"[\w./:@+-]+", seat) and re.fullmatch(r"[a-z_]+", category):
                        attempts.append(f"{seat} ({category})")
                reason = exc.category if isinstance(exc, _ReviewerUnavailable) else "quota_exhausted"
                detail = ", ".join(attempts) if attempts else "no dispatch"
                change = ReviewFailure(request, f"{reason} [{detail}]", "", unavailable=True)
                operation = uuid.uuid4().hex
            else:
                context = ReviewContext(state, request, actor, result.artifact_key, material.criteria,
                                        sample.evidence, sample.impacts, children, scope, ids, bindings=sample.bindings,
                                        handoff_ids=tuple(item["id"] for item in handoffs))
                if result.invalid_utf8 or result.output_truncated:
                    detail = "Truncated review output" if result.output_truncated else "Malformed UTF-8 in review output"
                    checked = ReviewInvalid(detail, "wait" if request.correction else "correct")
                else:
                    checked = validate_review(result.text, context)
                if scope and not isinstance(checked, ReviewInvalid) and checked.deferred_items:
                    proposed = ReviewVerdict(node.target_id, actor, checked.verdict, checked.summary,
                                             escalate_reason=checked.escalate_reason or None,
                                             deferred_items=list(checked.deferred_items))
                    normalized = _scope_deferral_items(proposed, workdir, sample.spec.allowed_paths,
                                                       v1_summary_items=True)
                    if normalized:
                        checked = replace(checked, deferred_items=tuple(normalized))
                    else:
                        checked = ReviewInvalid("Invalid cross-scope deferral", "wait" if request.correction else "correct")
                if isinstance(checked, ReviewInvalid):
                    if checked.action == "discard":
                        raise SchemaValidationError(checked.error)
                    error = checked.error
                    diagnostic = ""
                    if request.correction:
                        seat = actor if re.fullmatch(r"[\w./:@+-]{1,180}", actor) else reviewer_role
                        # Give the operator the seat and validation family, never the raw reply.
                        category = next((name for name in (
                            "candidate", "target", "issue", "deferral", "evidence", "verdict", "utf-8", "json",
                        ) if name in error.lower()), "protocol")
                        diagnostic = f"{seat} (review_invalid/{category})"
                    change = ReviewFailure(request, error, result.artifact_key, diagnostic=diagnostic)
                else:
                    change = checked
                operation = result.call_id
            if resolve_ref_sha(workdir, "HEAD") != candidate.candidate_sha:
                raise SchemaValidationError("Review candidate changed during review")
            self._review_workspace(workdir, candidate.tree_sha)
            evidence.read_repair_rfc(run_dir, sample.expected_hash, sample.recorded)
            current_events = self.store.get_events(run_id, limit=-1)
            if sample.indexed_artifacts(current_events, workdir=workdir) != artifacts:
                raise SchemaValidationError("Changed review artifacts")
            if evidence._confirmed_bindings(current_events) != evidence._confirmed_bindings(events):
                raise SchemaValidationError("Confirmed bindings changed during review")
            updated = self.store.commit_repair(
                node, change, expected_revision=state.revision, request_id=request.review_id,
                operation_id=f"review-result/{operation}", children=children, deferral_ids=ids if milestone else None,
            )
            if not updated:
                raise SchemaValidationError("Discarded stale review result")
            if isinstance(change, ReviewFailure):
                if updated.pending and updated.pending.kind == "review_wait":
                    raise _ReviewWaiting()
                if updated.pending != Pending("review", replace(request, correction=1)) or request.correction:
                    raise SchemaValidationError("Unexpected correction request")
                state, request = updated, updated.pending.request
                continue
            projection = compatibility_projection(updated)
            return ReviewVerdict(
                node.target_id, change.reviewer, updated.reviews[-1].effective_verdict, change.summary,
                blocking_issues=[BlockingIssue.from_dict(i) for i in projection["blocking_issues"]],
                known_limitations=[BlockingIssue.from_dict(i) for i in projection["known_limitations"]],
                nitpicks=projection["nitpicks"], downgraded_from=projection["downgraded_from"],
                escalate_reason=change.escalate_reason or None, deferred_items=list(change.deferred_items),
            )
        raise SchemaValidationError("Review correction exhausted")

    async def _run_review(
        self,
        *,
        run_id: str,
        reviewer_role: str,
        target_id: str,
        context_title: str,
        acceptance_criteria: list[str],
        diff_text: str,
        workdir: Path,
        artifact_key: str,
        overrides: dict[str, str],
        task_id: str | None = None,
        milestone_id: str | None = None,
        allowed_paths: list[str] | None = None,
        human_approval: dict[str, str] | None = None,
        policy_scope_note: str | None = None,
        pending_scope_deferrals: list[dict[str, Any]] | None = None,
        preferred: Sequence[str] = (),
        max_rate_limit_waits: int | None = None,
        recover_lineup_cli_errors: bool = False,
        cfg: BatonConfig | None = None,
        review_sample: evidence.ReviewSample | None = None,
    ) -> ReviewVerdict:
        if self.store.repair_contract(run_id) == Contract.V1:
            if review_sample is None:
                raise SchemaValidationError("Explicit review sample required for v1")
            request = review_sample.request
            node = NodeKey(run_id, "task" if task_id else "milestone", target_id)
            kinds = (("milestone", "milestone_review") if not task_id else
                     ("scope", "scope_review", "task_scope_review") if policy_scope_note is not None else
                     ("task", "task_review", "scene_core", "scene_core_review"))
            if (request.candidate.node != node or request.review_kind not in kinds
                    or (task_id or milestone_id) != target_id):
                raise SchemaValidationError("Incorrect review target or kind")
            approvals = tuple(filter(None, (policy_scope_note, json.dumps(human_approval) if human_approval else None)))
            return await self._run_v1_review(
                review_sample, reviewer_role=reviewer_role, workdir=workdir, artifact_key=artifact_key,
                overrides=overrides, milestone_id=milestone_id, preferred=preferred,
                max_rate_limit_waits=max_rate_limit_waits, cfg=cfg or self.cfg, approvals=approvals,
                pending_scope_deferrals=pending_scope_deferrals, allowed_paths=allowed_paths,
            )
        if review_sample is not None:
            raise SchemaValidationError("Legacy run cannot use a v1 review sample")
        criteria_md = "\n".join(f"- {c}" for c in acceptance_criteria) or "- Ensure correctness and cleanliness"
        scope_section = ""
        if allowed_paths:
            paths_md = "\n".join(f"- `{p}`" for p in allowed_paths)
            scope_section = (
                f"## Task Write-Scope Whitelist (`allowed_paths`)\n{paths_md}\n"
                "The worker is physically prohibited from modifying files outside `allowed_paths`.\n\n"
            )
        approval_section = ""
        if policy_scope_note is not None:
            approval_section = f"## Policy scope review\n{policy_scope_note}\n\n"
        elif human_approval:
            default_note = (
                "Proceed within the current allowed scope; defer out-of-whitelist changes to downstream/integration tasks."
                if task_id is not None else "Proceed within the approved RFC scope."
            )
            owner_note = human_approval.get("note") or default_note
            prior_reason = human_approval.get("prior_reason") or "Scope/plan blocker raised in previous attempt."
            approval_section = (
                "## Authoritative Human Project Owner Decision\n"
                f"- Previous blocker: {prior_reason}\n"
                "- Human owner decision: **APPROVED**\n"
                f"- Owner note: {owner_note}\n"
            )
            if task_id is not None:
                approval_section += (
                    "CRITICAL: The human project owner explicitly approved proceeding within the current scope. "
                    "Do NOT return `PLAN_AMENDMENT` or reject for requirements that require editing files outside "
                    "`allowed_paths` or changing the approved scope; evaluate ONLY the validity of the changes inside "
                    "the current scope and achievable acceptance criteria.\n\n"
                )
            else:
                approval_section += "Apply the owner's guidance when evaluating the integrated changes and gate evidence.\n\n"
        deferrals_key = ", `deferred_items` (as described above)" if policy_scope_note is not None else ""
        closure_section = ""
        if pending_scope_deferrals:
            deferrals_key += ", `resolved_deferral_ids` (as described above)"
            closure_section = (
                "## Pending scope deferrals\n"
                f"{json.dumps(pending_scope_deferrals, indent=2, ensure_ascii=False)}\n\n"
                "Verify each deferral against the integrated implementation and milestone gate receipts. "
                "Describe each deferral_id's implementation and verification evidence in `summary`. "
                "Return `PASS` only if every deferral is closed and include every confirmed ID exactly once "
                "in the `resolved_deferral_ids` array.\n\n"
            )
        prompt = (
            f"# Review Target: {context_title}\n\n"
            f"## Acceptance Criteria\n{criteria_md}\n\n"
            f"{scope_section}"
            f"{approval_section}"
            f"{closure_section}"
            f"## Git Diff\n```diff\n{diff_text or '(no diff)'}\n```\n\n"
            "Return ONLY a JSON object with keys: `target_id`, `reviewer`, `verdict` "
            "(`PASS` | `MINOR_FIX` | `MAJOR_REWORK` | `PLAN_AMENDMENT`), `summary`, `confidence`, "
            "`blocking_issues` (list of `{file, line, category, message, suggested_fix, tier}`), "
            f"`nitpicks` (list of strings), `escalate_reason`{deferrals_key}.\n"
            "IMPORTANT: Nitpicks MUST NOT cause rejection; only real defects/contract violations are blocking.\n"
            f"{_REVIEW_TIER_RULES}"
        )
        res, actor = await self._invoke_role(
            run_id=run_id,
            role_name=reviewer_role,
            prompt=prompt,
            workdir=workdir,
            artifact_key=artifact_key,
            model_overrides=overrides,
            task_id=task_id,
            milestone_id=milestone_id,
            fallback_on_error=True,
            preferred=preferred,
            **({"max_rate_limit_waits": max_rate_limit_waits} if max_rate_limit_waits is not None else {}),
            **({"recover_lineup_cli_errors": True} if recover_lineup_cli_errors else {}),
            **({"cfg": cfg} if cfg is not None else {}),
        )
        if res.status == "rate_limited":
            raise _ProviderQuotaExhausted(actor, res)
        if res.status != "ok":
            # No reviewer could run, so nothing was judged: stop for a person rather than reject the work.
            raise _ReviewerUnavailable(actor, res)
        try:
            parsed = extract_json_object(res.text)
            verdict = ReviewVerdict.from_dict(parsed, default_target=target_id, default_reviewer=actor)
        except SchemaValidationError as exc:
            return _MalformedReviewVerdict(
                target_id=target_id,
                reviewer=actor,
                verdict=VerdictKind.MINOR_FIX,
                summary=f"{_MALFORMED_REVIEW_PREFIX}: {exc}",
            )
        if verdict.known_limitations or verdict.downgraded_from:
            downgraded = f"; {verdict.downgraded_from} downgraded to PASS" if verdict.downgraded_from else ""
            self.store.log_event(
                run_id, "review_known_limitations", actor=verdict.reviewer, task_id=task_id,
                milestone_id=milestone_id,
                message=f"{target_id}: {len(verdict.known_limitations)} known limitation(s){downgraded}",
                payload={
                    "target_id": target_id, "artifact_key": artifact_key,
                    "downgraded_from": verdict.downgraded_from,
                    "items": [asdict(item) for item in verdict.known_limitations],
                },
            )
        if policy_scope_note is not None and verdict.verdict == VerdictKind.PASS:
            raw_items = parsed.get("deferred_items")
            if raw_items is not None and (
                not isinstance(raw_items, list) or len(raw_items) != len(verdict.deferred_items)
            ):
                return replace(
                    verdict, verdict=VerdictKind.PLAN_AMENDMENT,
                    escalate_reason="The policy review supplied malformed deferred_items.",
                )
        if pending_scope_deferrals and verdict.verdict == VerdictKind.PASS:
            expected_ids = sorted(item["deferral_id"] for item in pending_scope_deferrals)
            confirmed_ids = parsed.get("resolved_deferral_ids")
            if (
                not isinstance(confirmed_ids, list) or not all(isinstance(item, str) for item in confirmed_ids)
                or sorted(confirmed_ids) != expected_ids or verdict.blocking_issues or verdict.deferred_items
            ):
                return replace(
                    verdict, verdict=VerdictKind.MINOR_FIX,
                    summary=f"Milestone review did not confirm every scope deferral. {verdict.summary}".strip(),
                )
        return verdict

    def _build_task_prompt(
        self,
        spec: TaskSpec,
        worktree_dir: Path,
        feedback: str,
        *,
        human_approval: dict[str, str] | None = None,
        overlay: diagnosis.TaskOverlay | None = None,
    ) -> str:
        parts = [
            f"# Task {spec.id}: {spec.title}",
            f"**Tier**: {spec.tier.value}",
        ]
        if spec.description:
            parts.append(f"## Description\n{spec.description}")
        allowed_paths = overlay.allowed_paths if overlay is not None else spec.allowed_paths
        if allowed_paths:
            parts.append(
                "## Allowed File Paths (STRICT WHITELIST)\n"
                + "\n".join(f"- `{p}`" for p in allowed_paths)
            )
        if spec.acceptance_criteria:
            parts.append(
                "## Acceptance Criteria\n" + "\n".join(f"- {c}" for c in spec.acceptance_criteria)
            )
        if spec.verify_cmd:
            parts.append(f"## Verification Command\n`{spec.verify_cmd}`")
        shared_dirs = mounted_worktree_shared_dirs(worktree_dir)
        if shared_dirs:
            listed_dirs = ", ".join(f"`{d}`" for d in shared_dirs)
            parts.append(
                "## Shared Worktree Dependencies\n"
                f"Shared directories linked from the main repository: {listed_dirs}. "
                "Do NOT run dependency installation or upgrade commands (such as `npm install`, "
                "`pip install`, or `poetry update`) inside this task worktree."
            )
        if spec.golden_example:
            try:
                root = worktree_dir.resolve()
                golden_path = (root / spec.golden_example).resolve()
                if not golden_path.is_relative_to(root) or (golden_path.exists() and not golden_path.is_file()):
                    raise GitError("Golden example must be a regular file inside the task worktree")
                with golden_path.open(encoding="utf-8", errors="replace") as stream:
                    snippet = stream.read(6000)
            except FileNotFoundError:
                parts.append(f"## Golden Example Reference\nFollow the conventions in `{spec.golden_example}`.")
            except OSError as exc:
                # A planner may describe the example in words (spaces, `*`, `:`); that is not a path this
                # filesystem accepts, so pass it on as a reference instead of failing the task.
                if exc.errno not in (errno.EINVAL, errno.ENAMETOOLONG) and getattr(exc, "winerror", None) != 123:
                    raise GitError("Cannot read the task's golden example") from exc
                parts.append(f"## Golden Example Reference\nFollow the conventions in `{spec.golden_example}`.")
            except ValueError as exc:
                raise GitError("Cannot read the task's golden example") from exc
            else:
                parts.append(f"## Golden Example (`{spec.golden_example}`)\n```\n{snippet}\n```")
        if human_approval:
            owner_note = human_approval.get("note") or (
                "Proceed strictly within `allowed_paths`; defer out-of-whitelist edits to downstream/integration tasks."
            )
            prior_reason = human_approval.get("prior_reason")
            decision_lines = [
                "The human project owner APPROVED proceeding within the current `allowed_paths` whitelist.",
                f"Owner note: {owner_note}",
                "Implement all scenarios achievable strictly inside `allowed_paths` and ensure `verify_cmd` passes. "
                "Do NOT modify any file outside `allowed_paths`.",
            ]
            if prior_reason:
                decision_lines.insert(0, f"Previous scope blocker reviewed by owner: {prior_reason}")
            parts.append("## Authoritative Human Project Owner Decision\n" + "\n".join(decision_lines))
        if overlay is not None and overlay.retry_note:
            parts.append(overlay.retry_note)
        if feedback:
            parts.append(f"## Required Fixes / Context from Previous Attempt\n{feedback}")
        return "\n\n".join(parts)
