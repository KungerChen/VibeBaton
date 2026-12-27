"""Core async orchestration engine: DAG scheduling, mechanical gates, escalation, and quota cooldowns."""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import errno
import hashlib
import json
import logging
import os
import posixpath
import re
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, replace
from functools import partial
from itertools import count, takewhile
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator, TypedDict, TypeVar

from vibebaton import RESOURCE_ROOT
from . import credentials, diagnosis, evidence, handoff, model_catalog, plan_lint, pricing, scene_mode, studio_settings
from . import allocation, dispatch_policy, git_ops, review_repair as rr, review_separation as rs
from .dispatch_policy import Candidate, CandidatePredicate
from .allocation import compute_step_up_target, parse_model_spec, resolve_task_allocation
from .approval_policy import ApprovalPolicy, derive_preset, normalize_gates, resolve_launch_policy
from .cli_runner import CLIResult, interrupted_cli_usage, invoke_provider, review_template_error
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
from .regression_commands import inspect_regression
from .regression_lock import STUDIO_MILESTONE, has_regression_runner, regression_source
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
from .attention_delivery import FailureDelivery
from .notifier import build_deep_link, AttentionEvent, AttentionNotifier, ChannelResult, should_notify
from .panel_isolation import (
    panel_read_only_command as _panel_read_only_command,
    panel_read_only_provider as _panel_read_only_provider,
    read_only_cli_flags,
)
from .panel import PANEL_SYNTHESIZED, STAGE_PANEL, build_default_panel_settings, panel_settings_from_plan, run_panel_phase
from .report import compute_run_limit_state
from .unattended import unattended_message
from .unattended_meter import completion_payload, invoke_with_receipt, interruption_kind, is_launch_rejection, phase_state, wait_for_settlement
from .rfc_checker import REQUESTED_CHANGES, extract_boundary_sections, extract_verification_commands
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


def _json_markdown_fence(value: Any) -> str:
    """Serialize *value* as pretty JSON inside a Markdown fence longer than any inner backtick run."""
    payload = json.dumps(value, indent=2, ensure_ascii=False)
    max_ticks = max((len(match.group(0)) for match in re.finditer(r"`+", payload)), default=0)
    fence = "`" * max(3, max_ticks + 1)
    return f"{fence}json\n{payload}\n{fence}"


_ZH_OUTPUT_LANGUAGE_NOTE = (
    "## Output Language\n"
    "Write all human-readable prose (summaries, explanations, review messages, "
    "`suggested_fix`, `escalate_reason`, and progress notes) in Simplified Chinese. "
    "Keep JSON keys, verdict enums (`PASS`, `MINOR_FIX`, `MAJOR_REWORK`, `PLAN_AMENDMENT`), "
    "file paths, code, identifiers, and shell commands in English."
)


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
    # The RFC's title line, as the Guided blueprint card reads it, not the heading over what a revision asks for.
    spec = rfc_text.partition(REQUESTED_CHANGES)[0]
    title = next((line[2:].strip() for line in spec.splitlines() if line.startswith("# ")), "")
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
        self.actor = actor
        self.quota_kind = result.quota_kind
        detail = reason or result.quota_summary or result.failure_excerpt(300)
        prefix = (
            f"Provider billing/quota balance exhausted for {actor}"
            if result.quota_kind == "billing_exhausted"
            else f"Provider quota exhausted for {actor}"
        )
        super().__init__(prefix + (f": {detail}" if detail else ""))

    def parking_reason(self, seat: str) -> str:
        cause = "余额耗尽" if self.quota_kind == "billing_exhausted" else "冷却超时"
        return f"{seat}席位{cause}，没有可用的已授权备用。请恢复额度或调整席位后继续。"

from .engine_repair import (  # noqa: E402  Phase 32 flows; also re-exported names
    RepairGateFailed, RepairMixin, RepairStopped, _REPAIR_NOT_STARTED, _RepairCall, _ReviewCall, _ReviewWaiting,
    _WriterChanged, _active_pin, _retained_repair_seat, _within_launch, prepare_candidate_merge, task_review_duty,
)
from .engine_review import ReviewMixin  # noqa: E402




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


class _ReviewerUnavailable(_ProviderQuotaExhausted):
    """A review call failed on the role and every fallback; nothing was reviewed.

    Handled like quota exhaustion (the run waits for a person) instead of a rejection, which would
    send unchanged work through remediation rounds.
    """

    def __init__(self, actor: str, result: CLIResult, *, category: str = "review_unavailable") -> None:
        self.category = category
        detail = result.failure_excerpt(300)
        RuntimeError.__init__(self, f"Reviewer {actor} could not run ({result.status})" + (f": {detail}" if detail else ""))


class _RepairersLimited(_ProviderQuotaExhausted):
    """No seat that may write this repair has quota left. The run waits, and an approval goes on with the repair."""

    def __init__(self, seats: Mapping[str, str], *, unfinished: bool) -> None:
        # The engine never continues an unverified draft. This reason makes the approval start a new cycle.
        self.category = "unfinished_write" if unfinished else None
        listed = "".join(f"{seat} {state}。" for seat, state in seats.items())
        RuntimeError.__init__(self, (
            f"返修写到一半时额度用完。{listed}恢复后批准，从上一个完成的版本重新返修。未写完的修改留在原目录。"
            if unfinished else
            f"可返修的模型均无可用额度。{listed}恢复后批准即可继续返修，已完成的内容不变。"))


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


def _local_catalog(credentials_path: Path | None) -> list[model_catalog.ModelCatalogEntry]:
    """The catalog synced on this computer, which Studio also checks launches against."""
    path = credentials.default_credentials_path(credentials_path)
    cache = model_catalog.resolve_catalog_cache_path(
        path.with_name("model_catalog_cache.json") if credentials_path else None,
    )
    return model_catalog.get_model_catalog(cache_path=cache)["models"]


def record_model_upgrades(
    store: StateStore, run_id: str, config: BatonConfig, mode: str, overrides: dict[str, str],
    *, credentials_path: Path | None = None, panel_plan: dict[str, Any] | None = None,
    scenes: object = None,
) -> None:
    """Read local snapshots after admission. Diagnostics must never fail a committed launch."""
    with suppress(Exception):
        models = _local_catalog(credentials_path)
        dismissed = set(studio_settings.load_dismissed_model_upgrades(
            credentials.default_credentials_path(credentials_path)))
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


class _RunAttention:
    """Share notification preferences and phase receipts with standalone diagnostics."""

    def __init__(
        self, store: StateStore, config: Callable[[], BatonConfig], credentials_path: Path | None,
        notifier: AttentionNotifier | None = None,
    ) -> None:
        self.store = store
        self._attention_config = config
        self.notifier = notifier if notifier is not None else AttentionNotifier(credentials_path=credentials_path)
        self._failures: dict[str, FailureDelivery] = {}
        self._attention_run_id: str | None = None
        self._notified_episodes: set[tuple[str, str, str]] = set()

    def _claim_limit_notification(self, run_id: str, event_id: int) -> bool:
        # Manual diagnostics and the daemon can observe the same receipt concurrently.
        # Commit the claim before contacting any channel, never hold the writer during delivery.
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM events WHERE run_id=? AND kind='phase_attention_claimed' "
                "AND json_extract(payload_json, '$.limit_event_id')=?", (run_id, event_id),
            ).fetchone():
                return False
            self.store._log_event_in_conn(conn, run_id, "phase_attention_claimed", payload={"limit_event_id": event_id})
            return True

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
        episode = (category, milestone_id or "", task_id or str((extra or {}).get("limit_event_id", "")))
        if category != "failed" and episode in self._notified_episodes:
            return
        if extra and "limit_event_id" in extra and not self._claim_limit_notification(run_id, extra["limit_event_id"]):
            return
        if self.store.unattended_snapshot(run_id):
            message, action_hint = unattended_message(category, message, action_hint)
        # Claim the episode before dispatch can yield to a second caller.
        self._notified_episodes.add(episode)
        # Phase warnings share the existing limit notification preference.
        channel = "paused" if category == "limit_warning" else category
        event = AttentionEvent(run_id, channel, severity, title, message, action_hint, milestone_id, task_id)
        event.deep_link = build_deep_link(run_id)
        if category == "failed" and run_id in self._failures:
            self._failures[run_id].record(self.store, event)
            return
        channels: list[ChannelResult] = []
        try:
            settings = self._attention_config().notifications
            if should_notify(channel, settings, wait_sec):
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

    async def _phase_attention(self, run_id: str, *, stopping: bool = False) -> None:
        events = self.store.get_events(run_id, limit=-1)
        sent = {evidence._payload(e).get("limit_event_id") for e in events if e["kind"] == "human_attention_required"}
        for event in events:
            if event["kind"] != "limit_warning" or event["id"] in sent:
                continue
            warning = evidence._payload(event)
            await self._emit_attention(
                run_id, "limit_warning", "warning", "Phase usage warning",
                f"{warning['limit']} reached the warning threshold of {warning['limit_value']}.",
                "Check cumulative usage and the remaining phase allowance.",
                extra=dict(warning, limit_event_id=event["id"]),
            )
        if stopping:
            pause = compute_run_limit_state(events)["limit_pause"]
            if pause and pause["event_id"] not in sent:
                await self._emit_attention(
                    run_id, "paused", "warning", "Phase limit reached", pause["message"],
                    "Raise all reached limits above cumulative usage and resume manually.",
                    extra=dict(limit_event_id=pause["event_id"], hits=pause["hits"]),
                )


@dataclass(frozen=True, kw_only=True)
class _FilteredRepairCall(_RepairCall):
    filter_candidates: Callable[[list[Candidate]], list[Candidate]]
    guard: rs.DispatchGuard | None


class OrchestrationEngine(RepairMixin, ReviewMixin, _RunAttention):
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
        super().__init__(store, lambda: config_loader.current, credentials_path, notifier)
        self.package_root = (package_root or RESOURCE_ROOT).resolve()
        self.credentials_path = credentials_path
        self._provider_slots: dict[str, set[asyncio.Future[None]]] = {}
        self._merge_lock = asyncio.Lock()
        self._run_children: dict[str, set[asyncio.Task[bool]]] = {}
        self._phase_calls: dict[asyncio.Future[None], str] = {}
        self._phase_allocations: dict[tuple[str, str], tuple[dict, dict]] = {}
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
        ready_providers: Sequence[str] | None = None,
    ) -> str:
        """Create a lineage run with an immutable RFC and an exact starting ref.

        The DB reservation serializes launches across processes. A revision
        requires its parent to be settled and have a recorded result commit.
        ``ready_providers`` are those the caller's launch check found usable; None counts all of them.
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

        selection = dict(guided_launch_selection or {})
        # Keep legacy CLI event streams unchanged unless a lock was requested.
        if config.policies.subscription_only:
            selection.setdefault("subscription_only", True)
        if "_review_separation_snapshot" not in selection:
            policy, snap = (self.store.load_review_separation_snapshot(parent_run_id) if parent_run_id
                            else (config.policies.review_separation, None))
            # A revision keeps a rule in force as frozen, and checks again one its parent could not enforce.
            if policy != "relaxed" and not (snap and snap.active):
                specs = {r: (model_overrides or {}).get(r) or f"{rc.provider}:{rc.model}"
                         for r, rc in config.roles.items()}
                snap = rs.launch_activation(
                    config, specs, list(config.providers) if ready_providers is None else ready_providers,
                    _local_catalog(self.credentials_path),
                    bool(selection.get("subscription_only", config.policies.subscription_only)),
                )
            if snap and (policy != "relaxed" or snap.active):
                selection["_review_separation_snapshot"] = (policy, snap)
        try:
            created_run_id = self.store.create_lineage_run(
                self.repo_path, rid, parent_run_id=parent_run_id, mode=mode, plan_path=plan_path,
                model_overrides=model_overrides, prepare=prepare, base_ref=configured_base,
                approval_policy=approval_policy, guided_launch_selection=selection or guided_launch_selection, cfg=config,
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
        record_model_upgrades(
            self.store, created_run_id, config, mode, model_overrides or {}, credentials_path=self.credentials_path,
            panel_plan=cli_panel_plan or selection.get("panel"), scenes=selection.get("scenes"),
        )
        return created_run_id

    async def resume_run(self, run_id: str, *, retry_event_id: int | None = None) -> RunStatus:
        """Resume a nonterminal run after the prior executor has settled."""
        run = self.store.get_run(run_id)
        if not run or Path(run["repo_path"]).resolve() != self.repo_path:
            raise ValueError(f"Run '{run_id}' not found in this repository")
        resumed = self.store.resume_run(run_id, observed_event_id=retry_event_id)
        if retry_event_id is not None and resumed is None:
            return RunStatus(self.store.get_run(run_id)["status"])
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

    def _phase_stopped(self, run_id: str) -> bool:
        marker = self.store.unattended_snapshot(run_id)
        return bool(marker and phase_state(self.store.get_events(run_id, limit=-1), marker)["limit_pause"])

    def _waiting_sibling(self, run_id: str, task_id: str) -> bool:
        run = self.store.get_run(run_id)
        return (
            bool(run and run["status"] == RunStatus.WAITING_HUMAN)
            and not self.store.is_stop_requested(run_id)
            and not self.store.has_task_waiting_decision(run_id, task_id)
        )

    def _park_unreviewed_sibling(self, state: rr.NodeState, milestone_id: str) -> bool:
        rid, tid = state.node.run_id, state.node.target_id
        if state.review_required or not (self._phase_stopped(rid) or self._waiting_sibling(rid, tid)):
            return False
        if self.store.pending_task_merge(state.node):
            return False
        git_ops.seal_candidate_ref(self.repo_path, state.candidate)
        self.store.log_event(rid, "phase_task_sealed", task_id=tid, milestone_id=milestone_id, payload=asdict(state))
        return True

    def _verify_previous_milestone_delivery(self, run_id: str, prev_milestone_id: str, dev_branch: str) -> str | None:
        prev_state = self.store.get_repair_state(NodeKey(run_id, "milestone", prev_milestone_id))
        intent = prev_state.merge_intent if prev_state else None
        expected_target = f"refs/heads/{dev_branch}"
        if not intent or intent.path != rr.MergePath.DELIVERY or intent.target_ref != expected_target:
            return f"Previous milestone {prev_milestone_id} has no verified delivery intent targeting {dev_branch}"
        events = self.store.get_events(run_id, limit=-1)
        passed_ev = next(
            (e for e in reversed(events) if e["kind"] == "milestone_passed" and e["milestone_id"] == prev_milestone_id),
            None,
        )
        result_sha = evidence._payload(passed_ev).get("result_sha") if passed_ev else None
        if not result_sha:
            return f"Previous milestone {prev_milestone_id} is missing milestone_passed.result_sha"
        try:
            facts = git_ops.read_merge_facts(self.repo_path, intent, allow_descendant=True)
        except GitError as exc:
            return f"Previous milestone {prev_milestone_id} delivery verification failed: {exc}"
        if facts is None or facts.result_sha != result_sha:
            return f"Previous milestone {prev_milestone_id} delivery commit {result_sha} is not on {dev_branch}"
        return None

    async def _stop_if_paused(
        self, run: dict[str, Any] | None, in_flight: Iterable[asyncio.Task[bool]] = (),
    ) -> bool:
        if not run or run["status"] != RunStatus.PAUSED:
            return False
        pending = tuple(in_flight)
        # Replanning drains workers instead of cancelling a gate or merge
        # subprocess that could continue writing after its coroutine exits.
        replan = self.store.is_stop_requested(run["id"])
        # Keep the executor lock until every admitted writer has settled.
        limited = self._phase_stopped(run["id"])
        if not replan and not limited:
            for task in pending:
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if replan or limited:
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
                **reached,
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
            extra=dict(reached),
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
        await self._notify_decision(run_id, milestone_id, human_prompt, task_id=task_id, extra=extra)

    async def _notify_decision(self, run_id: str, milestone_id: str | None, human_prompt: str, *,
                               task_id: str | None = None, extra: dict[str, Any] | None = None) -> None:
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
            run_id, milestone_id, ("认证过期。 " if self.store.unattended_snapshot(run_id) else "") + str(exc),
            task_id=task_id, candidate_sha=candidate_sha, duration_sec=duration_sec,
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
                opened = json.loads(event["payload_json"]).get("decision_id")
                if scope and opened != scope.decision_id:
                    continue  # a quota stop may have been answered since
                decision_id = opened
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
    async def _provider_slot(self, provider: ProviderConfig) -> AsyncIterator[asyncio.Future[None]]:
        """Count existing holders against the current limit, including after a configuration reload."""
        active = self._provider_slots.setdefault(provider.name, set())
        while len(active) >= self.cfg.providers.get(provider.name, provider).max_concurrency:
            await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
        released = asyncio.get_running_loop().create_future()
        active.add(released)
        try:
            yield released
        finally:
            self._phase_calls.pop(released, None)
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

    def _billing_hits(self, provider: str) -> int | None:
        row = self._provider_quota_row(provider)
        return row.get("cooldown_hits", 0) if row and row.get("quota_kind") == "billing_exhausted" else None

    def _provider_is_billing_exhausted(self, provider: str) -> bool:
        return self._billing_hits(provider) is not None

    def _provider_ready(self, provider: str, within: float = 0) -> bool:
        return self.store.get_provider_cooldown(provider) <= within and not self._provider_is_billing_exhausted(provider)

    def _record_cooldown(self, run_id: str, limited: ProviderConfig, model: str, result: CLIResult,
                         task_id: str | None = None, milestone_id: str | None = None,
                         *, observed_billing_hits: int | None = None) -> float:
        if result.failure_kind == "billing_skipped":
            return 0.0  # Another call already recorded the exhausted balance.
        wait_sec = self.store.trigger_provider_cooldown(
            limited.name, backoff_schedule=limited.cooldown_backoff_sec, reason=result.failure_excerpt(240),
            explicit_wait_sec=result.retry_after_sec, reset_at=result.reset_at if result.reliable_reset else None,
            quota_kind=result.quota_kind or "window_cooldown", rate_limit_summary=result.quota_summary,
            observed_billing_hits=observed_billing_hits,
        )
        payload: dict[str, Any] = {"wait_sec": wait_sec, "model": model}
        message = f"{limited.name} hit rate limit; cooldown {wait_sec:.1f}s"
        if result.quota_kind == "billing_exhausted":
            payload["quota_kind"] = "billing_exhausted"
            message = f"{limited.name} billing quota exhausted"
        elif result.reliable_reset and result.reset_at is not None:
            payload["reset_at"] = result.reset_at
        self.store.log_event(run_id, "quota_rate_limited", actor=limited.name, task_id=task_id,
                             milestone_id=milestone_id, message=message, payload=payload)
        return wait_sec

    def _quota_stop(
        self, targets: Iterable[rr.RepairTarget], *, last: str = "", unfinished: bool = False,
    ) -> _RepairersLimited | None:
        """The wait for these writers, naming each model without quota and when it is expected back.

        ``last`` is the provider whose limit ended the repair, even if that limit was short and is over by now.
        """
        seats = {}
        for target in targets:
            if self._provider_is_billing_exhausted(target.provider):
                state = "余额用完"
            elif left := self.store.get_provider_cooldown(target.provider):
                state = f"限流，预计 {time.strftime('%m-%d %H:%M', time.localtime(time.time() + left))} 恢复"
            elif target.provider == last:
                state = "限流，已到恢复时间"
            else:
                continue
            seats[f"{target.provider}:{target.model}"] = state
        return _RepairersLimited(seats, unfinished=unfinished) if seats else None

    @staticmethod
    def _unchanged(check: Callable[[], object] | None) -> bool:
        """The failed writer left nothing behind. A check that cannot tell counts as a change."""
        try:
            return bool(check and check())
        except (GitError, SchemaValidationError):
            return False

    def _reassigned_ready_node_model(
        self,
        run_id: str,
        cfg: BatonConfig,
        current_provider: str,
        current_model: str = "",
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
        if prov not in cfg.providers or not self._provider_ready(prov):
            return None
        new_role, new_provider = cfg.resolve_role(role_name, model_overrides={role_name: spec})
        if new_provider is None:
            return None
        if new_provider.name == current_provider and (not current_model or new_role.model == current_model):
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
        if remaining > 0 and wake_check is not None and wake_check():
            return True
        while remaining > 0:
            await asyncio.sleep(min(remaining, 0.5))
            self._check_dispatch_pause(run_id)
            if wake_check is not None and wake_check():
                return True
            remaining = self.store.get_provider_cooldown(provider)
        return False

    def _record_candidate_writer(self, run_id: str, scope: rs.Scope, target_id: str, model_key: str,
                                 source: rs.Source, integrated: bool, *, candidate_sha: str | None = None) -> None:
        task_id = target_id if scope == "task" else None
        mid = self.store.get_task(run_id, task_id)["milestone_id"] if task_id else target_id
        self.store.log_event(run_id, rs.WRITER_EVENT, task_id=task_id, milestone_id=mid,
                             payload=dict(scope=scope, target_id=target_id, model_key=model_key,
                                          source=source, integrated=integrated, candidate_sha=candidate_sha))

    def _separation_guard(self, run_id: str, task_id: str | None, milestone_id: str,
                          source: rs.Source | None = None) -> rs.DispatchGuard:
        policy, snapshot = self.store.load_review_separation_snapshot(run_id)
        ledger = self.store.writer_ledger(run_id) if snapshot.active and policy != "relaxed" else rs.WriterLedger()
        return rs.dispatch_guard(policy, snapshot, ledger, task_id, milestone_id, source)

    @staticmethod
    def _no_candidate(actor: str) -> _ReviewerUnavailable:
        return _ReviewerUnavailable(actor, CLIResult("error", 1, "", rs.ERROR_UNSATISFIABLE, 0, []),
                                    category=rs.ERROR_UNSATISFIABLE)

    async def _check_plan_separation(self, run_id: str, plan: PlanDAG, cfg: BatonConfig,
                                     overrides: dict[str, str]) -> None:
        policy, snapshot = self.store.load_review_separation_snapshot(run_id)
        if not snapshot.active or policy == "relaxed":
            return
        ledger = self.store.writer_ledger(run_id)
        if ledger.records:
            return  # 续跑已有实际候选，每次派发单独核验。
        events = self.store.get_events(run_id, limit=-1)
        projected = rs.projected_reviews(plan, cfg, overrides, events, ledger, policy, snapshot,
                                         self._run_scene_table(run_id))
        for role, seats, guard in projected:
            await self._invoke_role(run_id, role, "", self.repo_path, "plan_check", overrides, cfg=cfg,
                                    candidate_predicate=guard, preflight=seats)

    async def _dispatch_provider(
        self, run_id: str, cfg: BatonConfig, role_name: str, active_provider: ProviderConfig,
        active_model: str, full_prompt: str, workdir: Path, artifact_key: str, *,
        record_role: bool, task_id: str | None = None, milestone_id: str | None = None,
        skip_on_cooldown: bool | Callable[[], bool] = False, preserve_artifacts: bool = False, guard_billing: bool = False,
        recover_cli_startup_errors: bool = False,
        review_call: _ReviewCall | None = None,
        reserve_repair: Callable[[str], dict[str, Any] | None] | None = None,
        scene_writer: bool = False,
        guard: rs.DispatchGuard | None = None,
        fallback_writer: bool = False,
        milestone_wake: Callable[[str, str], None] | None = None,
    ) -> CLIResult | None:
        """Check limits, dispatch under the provider's slot and record the actual attempt."""
        metadata: dict[str, Any] = {}
        marker = self.store.unattended_snapshot(run_id)
        marked = marker is not None
        record_role = record_role or marked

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
        async with self._provider_slot(active_provider) as released:
            self._check_dispatch_pause(run_id)
            guard_billing = guard_billing or review_call is not None or marked
            while True:
                if guard_billing and self._provider_is_billing_exhausted(active_provider.name):
                    skipped_quota("billing_exhausted")
                    return CLIResult("rate_limited", 1, "", "Billing exhausted", 0, [],
                                     quota_kind="billing_exhausted", failure_kind="billing_skipped")
                if milestone_wake and not self._provider_ready(active_provider.name):
                    milestone_wake(active_provider.name, active_model)
                cooldown = self.store.get_provider_cooldown(active_provider.name)
                if cooldown <= 0:
                    if marked and self._phase_calls:
                        await wait_for_settlement(self.store, run_id, self._phase_calls)
                        self._check_dispatch_pause(run_id)
                        # A refund can free the last slot just as another request exhausts the provider.
                        if not self._provider_ready(active_provider.name):
                            continue
                    break
                skip = skip_on_cooldown() if callable(skip_on_cooldown) else skip_on_cooldown
                if skip:
                    return None
                if review_call:
                    limits = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
                    if limits["reached"] is not None:
                        await self._pause_for_limit(run_id, limits, role_name=role_name, task_id=task_id,
                                                    milestone_id=milestone_id)
                quota_row = self._provider_quota_row(active_provider.name)
                reset_at_val = float(quota_row.get("reset_at") or 0.0) if quota_row else 0.0
                max_sleep = cfg.policies.max_quota_sleep_sec
                has_reset = reset_at_val > 0.0
                if cooldown > max_sleep and (has_reset or guard_billing or reserve_repair or max_sleep > 0):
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
                            reset_at=reset_at_val if has_reset else None,
                            reliable_reset=has_reset,
                        ),
                        reason=(
                            f"cooldown {cooldown:.0f}s{' until reset' if has_reset else ''} exceeds "
                            f"policies.max_quota_sleep_sec ({max_sleep}s)"
                        ),
                    )
                task = self.store.get_task(run_id, task_id) if task_id else None
                if task is not None:
                    self.store.update_task(run_id, task_id, status=TaskStatus.COOLDOWN)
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
                    if callable(skip_on_cooldown) and skip_on_cooldown():
                        return True
                    # A waiting sibling needs the executor lock released before its decision can be answered.
                    if task_id and self._waiting_sibling(run_id, task_id) and self.store.repair_contract(run_id) == Contract.V1:
                        raise RunLimitPause()
                    if milestone_wake:
                        # The effective lock may have changed before the old provider's timeout.
                        milestone_wake(active_provider.name, active_model)
                        return False
                    if guard_billing or reserve_repair:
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
                        active_model,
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
                if not woken_early and reassigned is None and not review_call and not milestone_wake:
                    reassigned = self._reassigned_ready_node_model(
                        run_id, cfg, active_provider.name, active_model,
                        role_name=role_name, task_id=task_id, milestone_id=milestone_id,
                    )
                if reassigned is not None:
                    raise _NodeModelReassigned(reassigned[0], reassigned[1])

            if not marked and not review_call and run_id in self._limited_runs:
                state = compute_run_limit_state(self.store.get_events(run_id, limit=-1))
                if state["reached"] is not None:
                    await self._pause_for_limit(
                        run_id,
                        state,
                        role_name=role_name,
                        task_id=task_id,
                        milestone_id=milestone_id,
                    )
            if reserve_repair and not guard:
                guard = self._separation_guard(run_id, task_id, milestone_id, "repair")
            waived_model = None
            if guard:
                # 冷却、等槽及人工改派后，在预约付费轮次之前重读。
                fresh = self._separation_guard(run_id, task_id, milestone_id, guard.source)
                if not fresh(active_provider.name, active_model):
                    if not (review_call and guard.allow_same_model_once and active_provider.name in cfg.providers
                            and self.store.review_waiver(review_call.request, review_call.purpose)):
                        raise self._no_candidate(role_name)
                    waived_model = rs.identity_key(active_provider.name, active_model, models=model_catalog.BUNDLED_MODELS)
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
                    waived_model=waived_model,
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
            elif preserve_artifacts or (marked and task_id and artifact_key.startswith(f"{task_id}_exec_")):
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
                if (self.store.repair_contract(run_id) == Contract.V1
                        and self.store.get_run(run_id)["status"] == RunStatus.WAITING_HUMAN):
                    raise RunLimitPause()
            # Output left under this key belongs to an earlier call; the new call must not inherit it.
            live_file = rt_dir / "live" / f"{artifact_key}.log"
            try:
                live_file.unlink(missing_ok=True)
            except OSError:
                pass
            writer_base = None
            writes = guard and guard.enforced and guard.source and guard.source != "conflict_resolver"

            def checkout() -> object:
                try:
                    return git_ops.writer_snapshot(workdir)
                except (OSError, GitError):
                    return object()  # differs from everything: what cannot be read counts as changed
            before = checkout() if writes else None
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
                        writer_base = before if isinstance(before, tuple) else git_ops.writer_snapshot(workdir)
                    except (OSError, GitError) as exc:
                        raise _WriterChanged("unverifiable_worker_input") from exc
                    metadata = dict(call_id=uuid.uuid4().hex, purpose="task_execute", artifact_key=artifact_key,
                                    node_kind="task", target_id=task_id, selection_source="scene" if scene_writer else "lineup",
                                    cycle=cycle,
                                    role=role_name, provider=active_provider.name, model=active_model)
                if marked and not metadata:
                    purpose = "planning" if role_name == "tactical_planner" else "panel"
                    metadata = dict(call_id=uuid.uuid4().hex, purpose=purpose, artifact_key=artifact_key,
                                    role=role_name, provider=active_provider.name, model=active_model)
                pending_allocation = (self._phase_allocations.get((run_id, task_id))
                                      if marked and metadata.get("purpose") == "task_execute" and task_id else None)
                self.store.log_event(
                    run_id, "role_invoked", actor=f"{role_name}:{active_model}",
                    task_id=task_id,
                    milestone_id=milestone_id,
                    message=f"Invoking {role_name} ({active_provider.name}/{active_model})",
                    # Names this call's prompt and output files under the run directory.
                    payload=metadata or {"artifact_key": artifact_key},
                    **({"allocation": pending_allocation} if pending_allocation else {}),
                )
                if pending_allocation:
                    self._phase_allocations.pop((run_id, task_id))
            def _record_writer(after: object = None) -> None:
                if not writes:
                    return
                snap = checkout() if after is None else after
                if snap == before:
                    return
                key = rs.identity_key(active_provider.name, active_model, models=model_catalog.BUNDLED_MODELS)
                source = "fallback" if fallback_writer else guard.source
                if reserve_repair and source == "repair":
                    source = self.store.repair_writer_source(run_id, metadata["call_id"])
                sha = snap[0] if isinstance(snap, tuple) else resolve_ref_sha(workdir, "HEAD")
                self._record_candidate_writer(run_id, guard.scope, guard.target_id, key, source, False,
                                              candidate_sha=sha)
                if task_id and milestone_id:
                    self._record_candidate_writer(run_id, "milestone", milestone_id, key, source, False,
                                                  candidate_sha=sha)
            started = time.monotonic()
            if marked:
                self._phase_calls[released] = run_id
            split_parts = review_call.parts if review_call else None
            try:
                res = await invoke_with_receipt(
                    invoke_provider, active_provider, marked,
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
                    **({"recover_startup_errors": True} if recover_cli_startup_errors or marked else {}),
                    **({"review_startup": True} if review_call else {}),
                    **({} if active_provider.type == "http" or split_parts else {"live_file": live_file}),
                )
            except (Exception, asyncio.CancelledError) as exc:
                if marked or metadata:
                    # A lost response does not prove the provider never started. Close its reservation.
                    self.store.log_event(
                        run_id, "role_completed", actor=f"{role_name}:{active_model}",
                        task_id=task_id, milestone_id=milestone_id,
                        payload=dict(metadata, status="error", exit_code=-1, failure_kind=interruption_kind(exc),
                                     duration_sec=round(time.monotonic() - started, 3), **interrupted_cli_usage(exc)),
                    )
                raise
            finally:
                if split_parts:
                    if provider_output.is_file():
                        try:
                            raw_out = provider_output.read_text(encoding="utf-8", errors="replace")
                            provider_output.write_text(split_parts.redact(raw_out), encoding="utf-8", newline="")
                        except OSError:
                            pass
                    try:
                        live_file.unlink(missing_ok=True)
                    except OSError:
                        pass

            if marked and is_launch_rejection(active_provider, res):
                res = replace(res, failure_kind="template_error")

            def save_reply() -> None:
                # Some CLIs only reply on stdout. Keep the actual reply used by the engine.
                if review_call:
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        reply = split_parts.redact(res.text) if split_parts else res.text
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
                    if (marked or reserve_repair or metadata.get("purpose") == "task_execute") and res.failure_kind:
                        metadata["failure_kind"] = res.failure_kind
                if not reserve_repair and not marked:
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
                    payload={**metadata, **completion_payload(res, active_provider, active_model, role_name)},
                )
                if marked:
                    await self._phase_attention(run_id)
            if writer_base and res.status != "ok":
                try:
                    after = None if res.status in ("timeout", "stalled") else git_ops.writer_snapshot(workdir)
                    if after is None or after != writer_base:
                        _record_writer(after)
                        raise _WriterChanged("failed_worker_may_have_written")
                except (OSError, GitError) as exc:
                    raise _WriterChanged("unverifiable_worker_output") from exc
            if reserve_repair or (marked and not review_call):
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
                _record_writer()
                if guard and guard.enforced and not guard.source:
                    key = rs.identity_key(active_provider.name, active_model, models=model_catalog.BUNDLED_MODELS)
                    self.store.log_event(run_id, rs.REVIEWER_EVENT, task_id=task_id, milestone_id=milestone_id,
                                         payload=dict(scope=guard.scope, target_id=guard.target_id, model_key=key,
                                                      candidate_sha=review_call.request.candidate.candidate_sha
                                                      if review_call else resolve_ref_sha(workdir, "HEAD")))
                # The reply is in the artifacts now. A failed call keeps its live output for diagnosis.
                try:
                    live_file.unlink(missing_ok=True)
                except OSError:
                    pass
            return res

    def _launch_selections(self, run_id: str) -> Iterator[dict[str, Any]]:
        for event in reversed(self.store.get_events(run_id, limit=-1)):
            if event["kind"] == "guided_launch_selection":
                raw = event.get("payload_json")
                try:
                    payload = json.loads(raw) if isinstance(raw, str) and raw else {}
                except (TypeError, ValueError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                if "subscription_only" in payload:
                    payload["subscription_only"] = bool(payload["subscription_only"])
                yield payload

    def _run_locale(self, run_id: str) -> str:
        """Resolve the run's output language from its launch selection or RFC snapshot."""
        for payload in self._launch_selections(run_id):
            if payload.get("locale") in ("zh", "en"):
                return str(payload["locale"])
        run = self.store.get_run(run_id)
        if run is None:
            return "en"
        return diagnosis.rfc_locale(run, self._runtime_dir(run_id))

    def _with_output_language(self, run_id: str, prompt: str) -> str:
        """Append a scoped Simplified Chinese prose rule when the run language is ``zh``."""
        if self._run_locale(run_id) == "zh" and _ZH_OUTPUT_LANGUAGE_NOTE not in prompt:
            return f"{prompt.rstrip()}\n\n{_ZH_OUTPUT_LANGUAGE_NOTE}\n"
        return prompt

    def _candidate_filter(
        self, run_id: str, cfg: BatonConfig, actor: str, task_id: str | None = None,
        milestone_id: str | None = None, predicate: CandidatePredicate | None = None,
    ) -> Callable[[list[Candidate]], list[Candidate]]:
        locked = self._guided_launch_selection(run_id).get("subscription_only", cfg.policies.subscription_only)
        providers = {name: vars(provider) for name, provider in cfg.providers.items()}
        # 场景与主链可能重叠，修复路由也会反复核验。同次派发只判定一次。
        decisions: dict[Candidate, bool] = {}

        def select(candidates: list[Candidate]) -> list[Candidate]:
            fresh = list(dict.fromkeys(c for c in candidates if c not in decisions))
            if fresh:
                kept = dispatch_policy.filter_dispatch_candidates(
                    fresh, subscription_only=locked, providers_cfg=providers, candidate_predicate=predicate,
                )
                if len(kept) != len(fresh):
                    self.store.log_event(
                        run_id, "dispatch_candidates_blocked", actor=actor, task_id=task_id, milestone_id=milestone_id,
                        payload={**dispatch_policy.describe_filtered(fresh, kept), "subscription_only": locked},
                    )
                accepted = set(kept)
                decisions.update((c, c in accepted) for c in fresh)
            return [c for c in candidates if decisions[c]]

        return select

    def _repair_route(
        self, call: _RepairCall, events: list[dict[str, Any]], failed: set[rr.RepairTarget],
    ) -> rr.RepairRouting:
        route = super()._repair_route(call, events, failed)
        if not isinstance(call, _FilteredRepairCall):
            return route
        allowed = set(call.filter_candidates([(t.provider, t.spec) for t in route.availability]))
        filtered = replace(route, availability={
            t: status if (t.provider, t.spec) in allowed else "unavailable"
            for t, status in route.availability.items()
        })
        if call.guard and call.guard.blocked:
            healing = bool(call.active and not call.quota_resume)
            if (rr.choose_repair(call.state, filtered, self_heal=healing).reason == "unavailable"
                    and rr.choose_repair(call.state, route, self_heal=healing).action != "stop"):
                raise self._no_candidate(call.state.node.target_id)
        return filtered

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
        candidate_predicate: CandidatePredicate | None = None,
        preflight: list[Candidate] | None = None,
    ) -> tuple[CLIResult, str] | None:
        """Dispatch a prompt to a logical role with hot-reload, concurrency slots & quota cooldown.

        A preflight only checks the seats and never reserves a provider call.
        Active review separation waits on a rate-limited reviewer within the configured budget.
        ``fallback_on_error`` enables fallback for other errors on the normal dispatch path.
        """
        cfg = self.cfg if cfg is None else cfg
        if candidate_predicate is None and (review_call or repair_call):
            candidate_predicate = self._separation_guard(run_id, task_id, milestone_id, "repair" if repair_call else None)
        guard = candidate_predicate if isinstance(candidate_predicate, rs.DispatchGuard) else None
        if guard and review_call and guard.enforced and guard.source is None:
            guard.allow_same_model_once = self.store.review_waiver(review_call.request, review_call.purpose)
        select = self._candidate_filter(run_id, cfg, role_name, task_id, milestone_id, candidate_predicate)
        if preflight is not None:
            if not select(preflight) and guard and guard.blocked:
                unavailable = self._no_candidate(guard.target_id)
                unavailable.guard = guard
                raise unavailable
            return None
        wait_for_review = bool(guard and not guard.source and guard.enforced)
        if repair_call:
            # Consume preferred, primary and fallback seats exclusively through the frozen plan.
            return await self._invoke_repair_targets(
                _FilteredRepairCall(**vars(repair_call), filter_candidates=select, guard=guard),
                prompt, workdir, artifact_key, milestone_id, max_rate_limit_waits,
            )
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
                if done.get("login_approved") or done.get("failure_kind") in rr.CUT_SHORT:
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
            targets = [FallbackTarget(*c) for c in select([(t.provider, t.model) for t in targets])]
            if not targets:
                if guard and guard.blocked:
                    raise self._no_candidate(role_name)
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
        full_prompt = self._with_output_language(run_id, full_prompt)

        def scene_fallback(target: str, reason: str) -> None:
            self.store.log_event(
                run_id, "scene_fallback", actor=role_name, task_id=task_id, milestone_id=milestone_id,
                message=f"{target} unavailable ({reason}); trying the next target for {role_name}",
                payload={"role": role_name, "target": target, "reason": reason},
            )

        # 同一条静态链一次过滤，整链被拒时只写一条含全部原因的事件。
        scenes = {}
        for spec in preferred:
            if spec.partition(":")[0] in cfg.providers:
                scenes[spec] = cfg.resolve_role(role_name, model_overrides={role_name: spec})
        chain = [(p.name, r.model) for r, p in scenes.values() if p is not None]
        if provider is not None:
            chain.append((provider.name, role.model))
            if milestone_targets is None:
                chain.extend((fb.provider, fb.model) for fb in role.fallback)
        eligible = set(select(chain))
        direct_scene = None
        for spec in preferred:
            target_role, target_provider = scenes.get(spec, (None, None))
            if target_provider is None:
                scene_fallback(spec, "provider_missing")
                continue
            if (target_provider.name, target_role.model) not in eligible:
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
                    preserve_artifacts=True, recover_cli_startup_errors=True, review_call=review_call, guard=guard,
                    scene_writer=True,
                )
            except _NodeModelReassigned as reassigned:
                target_provider = reassigned.provider
                if not select([(target_provider.name, reassigned.model)]):
                    if guard and guard.blocked:
                        raise self._no_candidate(role_name)
                    return CLIResult("error", 1, "", "No available fallback", 0, []), role_name
                target_role = replace(target_role, provider=reassigned.provider.name, model=reassigned.model)
                preferred_result = await self._dispatch_provider(
                    run_id, cfg, role_name, target_provider, target_role.model, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, skip_on_cooldown=True,
                    preserve_artifacts=True, recover_cli_startup_errors=True, review_call=review_call, guard=guard,
                )
            if preferred_result is None:
                scene_fallback(target, "cooldown")
                continue
            if preferred_result.status == "ok":
                self.store.reset_provider_backoff(target_provider.name, only_if_expired=True)
                return preferred_result, target
            if preferred_result.status == "rate_limited":
                self._record_cooldown(run_id, target_provider, target_role.model, preferred_result, task_id, milestone_id)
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
                candidates = [(fb.provider, fb.model) for fb in role.fallback]
            else:
                current = rr.RepairTarget.from_spec(role_name, active_provider.name, active_model)
                candidates = [(t.provider, t.spec) for t in milestone_targets()
                              if t != current and t not in attempted_writers]
            return [FallbackTarget(*c) for c in select(candidates)]

        primary_allowed = (provider.name, role.model) in eligible
        remaining_fallbacks = writer_fallbacks()
        following_auth_failure = False
        last_non_auth: tuple[CLIResult, str] | None = prior_failure

        def _ready_fallback_available(within: float = 0) -> bool:
            return any(fb.provider in cfg.providers and self._provider_ready(fb.provider, within)
                       for fb in remaining_fallbacks)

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
                if skip_unavailable and not self._provider_ready(fb.provider):
                    continue
                return fb
            return None

        if not primary_allowed:
            substitute = _pop_next_fallback()
            if substitute is None:
                if guard and guard.blocked:
                    raise self._no_candidate(role_name)
                return CLIResult("error", 1, "", "No available fallback", 0, []), f"{provider.name}:{role.model}"
            active_provider = provider = cfg.providers[substitute.provider]
            active_model = substitute.model

        while True:
            if review_call:
                rate_limit_attempts = retries.get((active_provider.name, active_model), 0)
            switch = False
            recheck_after_slot = False
            # A legacy role can retry a known exhausted provider. Its reply cannot clear a newer hit.
            billing_hits = self._billing_hits(active_provider.name)
            if remaining_fallbacks:
                cooldown = self.store.get_provider_cooldown(active_provider.name)
                exhausted = billing_hits is not None
                recheck_after_slot = review_call is not None and cooldown <= 0
                over_limit = review_call and (exhausted or cooldown > cfg.policies.max_quota_sleep_sec)
                switch = over_limit or ((cooldown > 0 or exhausted) and _ready_fallback_available())
                if wait_for_review and not exhausted:
                    switch = False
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
                    skip_on_cooldown=recheck_after_slot, guard=guard,
                    fallback_writer=(active_provider.name, active_model) != (role.provider, role.model),
                    reserve_repair=(lambda key: reserve_milestone(key, active_provider.name, active_model))
                    if reserve_milestone else None,
                    scene_writer=direct_scene == (active_provider.name, active_model),
                    **({"milestone_wake": milestone_wake} if milestone_wake else {}),
                )
            except _ProviderQuotaExhausted as exc:
                if not isinstance(exc, _ReviewerUnavailable) and (
                    wait_for_review or (not review_call and not self.store.unattended_snapshot(run_id))
                ):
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
                if not select([(active_provider.name, active_model)]):
                    if guard and guard.blocked:
                        raise self._no_candidate(role_name)
                    return CLIResult("error", 1, "", "No available fallback", 0, []), f"{active_provider.name}:{active_model}"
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
                if res.status not in ("ok", "rate_limited") and self.store.unattended_snapshot(run_id):
                    self._verify_milestone_attempt(run_id, milestone_id, res, workdir)
                attempted_writers[rr.RepairTarget.from_spec(role_name, active_provider.name, active_model)] = res
            if res.status == "auth_failed":
                last_auth = active_provider.name
                if milestone_targets is not None:
                    remaining_fallbacks = writer_fallbacks()
            elif not review_call or res.failure_kind not in ("template_error", "billing_skipped"):
                last_non_auth = res, actor
            if res.status == "ok":
                self.store.reset_provider_backoff(active_provider.name, only_if_expired=True,
                                                  observed_billing_hits=billing_hits)
                return res, actor

            if res.status == "rate_limited" and res.failure_kind != "billing_skipped":
                wait_sec = self._record_cooldown(run_id, active_provider, active_model, res, task_id, milestone_id,
                                                 observed_billing_hits=billing_hits)
                is_billing = res.quota_kind == "billing_exhausted" or (
                    wait_sec == 0 and self._provider_is_billing_exhausted(active_provider.name))
                if milestone_targets is not None and not _ready_fallback_available() and not self._unchanged(
                        lambda: git_ops.check_sealed_candidate(workdir, self.store.get_repair_state(
                            NodeKey(run_id, "milestone", milestone_id)).candidate)):
                    raise _ProviderQuotaExhausted(actor, res)  # no wait can continue a half-written checkout
                if wait_for_review and not is_billing:
                    if rate_limit_attempts >= max_rate_limit_waits or wait_sec > cfg.policies.max_quota_sleep_sec:
                        raise _ProviderQuotaExhausted(actor, res)
                    rate_limit_attempts += 1
                    retries[active_provider.name, active_model] = rate_limit_attempts
                    continue
                if following_auth_failure and not review_call and not self.store.unattended_snapshot(run_id):
                    return res, actor
                if is_billing or (wait_sec > cfg.policies.max_quota_sleep_sec and self.store.unattended_snapshot(run_id)):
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
                    elif not _ready_fallback_available(cfg.policies.max_quota_sleep_sec):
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
            elif res.failure_kind == "billing_skipped" and not review_call and self.store.unattended_snapshot(run_id):
                pass  # The marked writer must still try the rest of its authorized seats.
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

        with regression_source(gate_db=self.store.db_path, project=self.repo_path, scope=scope,
                               credentials_path=self.credentials_path):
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
                target_id = scope_id if isolate_at else scope_id.removeprefix("task_")
                task = self.store.get_task(run_id, target_id)
                mid = task["milestone_id"] if task else (scope_id if isolate_at else
                      scope_id.removeprefix("milestone_").rsplit("_fix_r", 1)[0])
                tid = target_id if task else None

                def changes() -> tuple[str, str]:
                    return (resolve_ref_sha(merge_wt, "HEAD"),
                            _run_git(merge_wt, ["diff", "--no-ext-diff", "--no-textconv", "HEAD", "--binary"]).stdout)

                guard = self._separation_guard(run_id, tid, mid, "conflict_resolver")
                before = changes() if guard.enforced else None
                res, actor = await self._invoke_role(
                    task_id=tid, milestone_id=mid,
                    candidate_predicate=guard,
                    run_id=run_id,
                    role_name=role_name,
                    prompt=prompt,
                    workdir=merge_wt,
                    artifact_key=f"merge_{scope_id}_resolve_{attempts + 1}",
                    model_overrides=json.loads(run.get("model_overrides_json") or "{}"),
                )
                if before is not None and changes() != before:
                    provider, _, model = actor.partition(":")
                    key = rs.identity_key(provider, model, models=model_catalog.BUNDLED_MODELS)
                    sha = resolve_ref_sha(merge_wt, "HEAD")
                    if tid:
                        self._record_candidate_writer(run_id, "task", tid, key, "conflict_resolver", False,
                                                      candidate_sha=sha)
                    self._record_candidate_writer(run_id, "milestone", mid, key, "conflict_resolver", False,
                                                  candidate_sha=sha)
                attempts += 1
                if on_resolution_attempt is not None:
                    on_resolution_attempt(files.copy())
                return res.status == "ok"

            cancel_event = threading.Event()
            cancel_lock = threading.Lock()
            active_futures: set[concurrent.futures.Future[Any]] = set()
            active_tasks: set[asyncio.Task[Any]] = set()

            def _cancel_merge_callbacks() -> None:
                with cancel_lock:
                    cancel_event.set()
                    futures = list(active_futures)
                for task in list(active_tasks):
                    if not task.done():
                        task.cancel()
                for fut in futures:
                    fut.cancel()

            def _run_on_loop(coro_factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
                with cancel_lock:
                    if cancel_event.is_set():
                        raise concurrent.futures.CancelledError()
                    fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
                    done_event = threading.Event()
                    active_futures.add(fut)

                    def _schedule() -> None:
                        if cancel_event.is_set() or fut.cancelled():
                            done_event.set()
                            return
                        try:
                            task = loop.create_task(coro_factory())
                        except BaseException as exc:
                            done_event.set()
                            if not fut.done():
                                fut.set_exception(exc)
                            return
                        active_tasks.add(task)

                        def _on_task_done(done_task: asyncio.Task[Any]) -> None:
                            active_tasks.discard(done_task)
                            done_event.set()
                            if fut.done():
                                return
                            if done_task.cancelled():
                                fut.cancel()
                            elif (exc := done_task.exception()) is not None:
                                fut.set_exception(exc)
                            else:
                                fut.set_result(done_task.result())

                        task.add_done_callback(_on_task_done)

                    try:
                        loop.call_soon_threadsafe(_schedule)
                    except BaseException:
                        active_futures.discard(fut)
                        raise
                try:
                    return fut.result()
                finally:
                    with cancel_lock:
                        active_futures.discard(fut)
                    done_event.wait()

            def resolver(merge_wt: Path, files: list[str], context: str) -> bool:
                if cancel_event.is_set():
                    raise concurrent.futures.CancelledError()
                return _run_on_loop(lambda: resolve_conflict(merge_wt, files, context))

            def gate_checker(merge_wt: Path) -> bool:
                if cancel_event.is_set():
                    raise concurrent.futures.CancelledError()
                suite = _run_on_loop(
                    lambda: self._run_gates(run_id, "merge", scope_id, gate_commands or [], merge_wt)
                )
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
                cancel_event=cancel_event,
            ))
            merged_ok = False
            try:
                result = await asyncio.shield(merge)
                merged_ok = True
            except asyncio.CancelledError:
                _cancel_merge_callbacks()
                raise
            except MergeConflictError as exc:
                if unavailable := _caused_by(exc, _ReviewerUnavailable):
                    raise unavailable from None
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
        pending = self._failures[run_id] = FailureDelivery()
        try:
            result_status = await self._execute_locked(run_id, token)
            if result_status == RunStatus.FAILED:
                result_status = await self._after_run_failed(run_id, pending) or result_status
            return result_status
        finally:
            await pending.finish(self)

    async def _execute_locked(self, run_id: str, token: str) -> RunStatus:
        self._run_children[run_id] = set()
        normal_exit = False
        cancelled = False
        result_status: RunStatus | None = None
        try:
            try:
                result_status = await self._execute_run_claimed(run_id)
                normal_exit = True
            finally:
                children = self._run_children.pop(run_id, set())
                if children:
                    replan = self.store.is_stop_requested(run_id)
                    if (not replan and (not normal_exit or result_status == RunStatus.PAUSED)
                            and not self._phase_stopped(run_id)):
                        for child in children:
                            if not child.done():
                                child.cancel()
                    try:
                        await asyncio.gather(*children, return_exceptions=True)
                    except BaseException:
                        for child in children:
                            if not child.done():
                                child.cancel()
                        with suppress(BaseException):
                            await asyncio.wait_for(asyncio.gather(*children, return_exceptions=True), timeout=5.0)
                        raise
                if self.store.get_run(run_id)["status"] == RunStatus.PAUSED and self._phase_stopped(run_id):
                    await self._phase_attention(run_id, stopping=True)
                    result_status = RunStatus.PAUSED
                if normal_exit:
                    self.store.audit_review_waivers(run_id)
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            self._limited_runs.discard(run_id)
            self._failures.pop(run_id)
            self.store.release_run_execution(run_id, token, cancelled=cancelled)
        return result_status

    async def _after_run_failed(self, run_id: str, pending: FailureDelivery | None = None) -> RunStatus | None:
        """Diagnose a run that just failed, read-only and at most once per failure.

        Under ``[diagnosis].auto_apply`` and its guards, the proposal is then applied through the
        same retry transaction as a human's and the run executes once more in this process.
        Never raises. Returns the status after that continuation, or ``None`` when the run stays FAILED.
        """
        try:
            marker = self.store.unattended_snapshot(run_id)
        except (ValueError, sqlite3.Error):
            _LOGGER.exception("Cannot read unattended snapshot for run %s", run_id)
            return None
        if marker and self._phase_stopped(run_id):
            await self._phase_attention(run_id, stopping=True)
            return RunStatus.PAUSED
        result = None
        try:
            cfg = self.cfg
            if marker:
                cfg = replace(cfg, diagnosis=replace(cfg.diagnosis, auto_on_failure=True, auto_apply=marker.auto_apply))
            result = await diagnosis.auto_diagnose_failed_run(
                self.store, cfg, self.repo_path, run_id,
                credentials_path=self.credentials_path,
                # Wrapping the default adapter would suppress its structured startup failures.
                cli_executor=None if run_provider_cli is _default_cli_executor else run_provider_cli,
            )
        except Exception:  # noqa: BLE001 - a diagnosis problem must not surface as a run error
            _LOGGER.exception("Failure diagnosis of run %s did not complete", run_id)
        if pending:
            pending.diagnosis = result
        if not marker and not self.cfg.diagnosis.auto_apply:
            return None
        if marker:
            stopped = self._phase_stopped(run_id)
            await self._phase_attention(run_id, stopping=stopped)
            if stopped:
                self._log_auto_apply_skip(run_id, result, "limit_reached")
                return RunStatus.PAUSED
        try:
            return await self._auto_apply(run_id, result, pending)
        except Exception:  # noqa: BLE001 - nor may the auto-apply step
            _LOGGER.exception("Auto-applying the diagnosis of run %s did not complete", run_id)
            run = self.store.get_run(run_id)
            return RunStatus(run["status"]) if run and run["status"] != RunStatus.FAILED.value else None

    def _log_auto_apply_skip(
        self, run_id: str, result: dict[str, Any] | None, reason: str | None, detail: str = "",
    ) -> None:
        payload = {"diagnosis_id": result["diagnosis_id"] if result else None, "reason": reason}
        self.store.log_event(
            run_id, diagnosis.AUTO_APPLY_SKIPPED, message=f"Auto-apply skipped: {reason}",
            payload={**payload, "detail": detail} if detail else payload,
        )

    async def _auto_apply(self, run_id: str, result: dict[str, Any] | None, pending: FailureDelivery | None) -> RunStatus | None:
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
            self._log_auto_apply_skip(run_id, result, reason, detail)
            if pending:
                pending.reason = reason
            return None
        if pending:
            pending.recovered = True
        if self.store.unattended_snapshot(run_id):
            return await self.resume_run(run_id, retry_event_id=retried.retry_event_id)
        # Legacy runs allow only one continuation.
        self._auto_applying.add(run_id)
        try:
            return await self.resume_run(run_id, retry_event_id=retried.retry_event_id)
        finally:
            self._auto_applying.discard(run_id)

    async def _execute_run_claimed(self, run_id: str) -> RunStatus:
        run = self.store.get_run(run_id)

        try:
            if await self._stop_if_paused(run):
                return RunStatus.PAUSED
            if run["status"] == RunStatus.WAITING_HUMAN:
                return RunStatus.WAITING_HUMAN

            marker = self.store.unattended_snapshot(run_id)
            cfg = self.cfg if marker else self.config_loader.reload(force=True)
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
            if not marker and (cfg.limits.has_any_limit or prior_state["had_limits_event"]):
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
            if not marker and cfg.limits.has_any_limit:
                self._limited_runs.add(run_id)
            else:
                self._limited_runs.discard(run_id)

            from .milestone_recovery import run_pending

            await run_pending(self, run_id)
            try:
                handoff.cleanup_takeover_worktrees(self.store, self.repo_path, cfg, run_id)
            except (GitError, OSError, handoff.HandoffConflictError) as exc:
                if self.store.interrupt_retry_for_takeover(run_id, str(exc)):
                    await self._emit_attention(run_id, "failed", "error", "Run failed",
                                               self.store.get_run(run_id)["summary"], "")
                    return RunStatus.FAILED
                latest_retry = next(
                    (e for e in reversed(self.store.get_events(run_id, limit=-1)) if e["kind"] == "failure_retried"),
                    None,
                )
                if latest_retry and json.loads(latest_retry["payload_json"] or "{}").get("mode") == "handoff":
                    summary = f"Takeover worktree cleanup failed after handoff: {exc}"
                    self.store.pause_run(run_id, summary=summary)
                    await self._emit_attention(
                        run_id, "paused", "warning", "Run paused", summary,
                        "Resolve the takeover worktree and resume the run.",
                    )
                    return RunStatus.PAUSED
                raise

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
                return await self._fail_run(
                    run_id, f"RFC file missing: {rfc_path}", title="RFC file missing",
                    action_hint="Restore the RFC file and rerun.",
                )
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
                pause_after_plan = marker.pause_after_plan if marker else self._guided_launch_selection(run_id).get(
                    "pause_after_plan"
                )
                if pause_after_plan is True:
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

                await self._check_plan_separation(run_id, plan, cfg, overrides)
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

                    if index and self.store.repair_contract(run_id) == Contract.V1:
                        prev_id = plan.milestones[index - 1].id
                        chain_err = self._verify_previous_milestone_delivery(run_id, prev_id, dev_branch)
                        if chain_err:
                            self.store.log_event(
                                run_id, "repair_stopped", milestone_id=milestone.id, message=chain_err,
                                payload={
                                    "reason": "milestone_delivery_chain_broken",
                                    "previous_milestone_id": prev_id,
                                    "dev_branch": dev_branch,
                                },
                            )
                            return await self._fail_run(
                                run_id, f"{chain_err}. Workspace preserved; use return_handoff_run or start a new run.",
                                milestone_id=milestone.id,
                                title="Milestone delivery chain broken",
                                action_hint="Run return_handoff_run to hand off the preserved branch, or start a new run.",
                            )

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
                        return await self._fail_run(
                            run_id, summary, title="Milestone failed", milestone_id=milestone.id,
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
            prompt = exc.parking_reason("执行") if marker and type(exc) is _ProviderQuotaExhausted else str(exc)
            milestone_id = task_id = details = None
            if guard := getattr(exc, "guard", None):
                # The plan check stopped before any work: name the node that needs another reviewer, and who cannot be it.
                details = {"model": ", ".join(sorted(guard.blocked_models))}
                milestone_id = guard.target_id
                if guard.scope == "task":
                    task_id, milestone_id = milestone_id, self.store.get_task(run_id, milestone_id)["milestone_id"]
            await self._request_human_decision(run_id, milestone_id, prompt, candidate_sha=run["start_sha"], task_id=task_id,
                                               reason=getattr(exc, "category", None), details=details)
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
            if self.store.list_open_decisions(run_id):
                return RunStatus(current["status"])  # a failed run takes no answer, and an open question no retry
            return await self._fail_run(
                run_id, f"Unhandled error: {exc}", title="Run failed", action_hint="Inspect the run events in Studio.",
            )

    async def _fail_run(
        self, run_id: str, summary: str, *, title: str, action_hint: str, milestone_id: str | None = None,
    ) -> RunStatus:
        self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary, preserve_pause=True)
        current = self.store.get_run(run_id)
        status = RunStatus(current["status"])
        if status != RunStatus.FAILED:
            await self._stop_if_paused(current)
            return status
        try:
            if milestone_id is not None and is_git_repository(self.repo_path):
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
            metered_dispatch=(settings.cross_review or run_id in self._limited_runs
                              or self.store.unattended_snapshot(run_id) is not None),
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
        prompt = self._with_output_language(run_id, prompt)
        targets = [(provider, model)] + [(fb.provider, fb.model) for fb in fallback]
        allowed = self._candidate_filter(run_id, cfg, artifact_key)(targets)
        remaining = [target for target in allowed if target[0] in cfg.providers]
        if not remaining:
            raise RuntimeError(f"No configured provider for panel call {artifact_key} ({provider}/{model})")
        deferred: list[Candidate] = []
        last_limit: CLIResult | _ProviderQuotaExhausted | None = None

        def recovered() -> Candidate | None:
            return next((target for target in deferred if self._provider_ready(target[0])), None)

        def ready_backup() -> bool:
            return recovered() is not None or any(self._provider_ready(other) for other, _ in remaining)

        while remaining or deferred:
            # Each target can be deferred once before launch. A dispatched call is never requeued.
            restored = recovered()
            if restored:
                deferred.remove(restored)
                name, target_model = restored
            elif remaining:
                name, target_model = remaining.pop(0)
                if not self._provider_ready(name) and ready_backup():
                    deferred.append((name, target_model))
                    continue
            else:
                break
            active = cfg.providers[name]
            if read_only_flags is not None:
                # A fallback can be another CLI, so each target gets the flags of its own launcher.
                flags = read_only_flags if name == provider else read_only_cli_flags(active)
                active = _panel_read_only_provider(active, flags)
            try:
                res = await self._dispatch_provider(
                    run_id, cfg, artifact_key, active, target_model, prompt, cwd, artifact_key,
                    record_role=panel_cfg is not None or run_id in self._limited_runs, guard_billing=True,
                    skip_on_cooldown=ready_backup,
                )
            except _ProviderQuotaExhausted as exc:
                if type(exc) is not _ProviderQuotaExhausted:
                    raise
                if not isinstance(last_limit, CLIResult) or last_limit.failure_kind == "billing_skipped":
                    last_limit = exc
                res = None
            if res is None or res.failure_kind == "billing_skipped":
                # A skipped backup must not replace the receipt of an actual call.
                last_limit = last_limit or res
                if not restored and (remaining or deferred):
                    deferred.append((name, target_model))
                continue
            if res.status == "rate_limited":
                self._record_cooldown(run_id, active, target_model, res)
                last_limit = res
                continue
            if res.status == "ok":
                self.store.reset_provider_backoff(name, only_if_expired=True)
            return res
        if isinstance(last_limit, _ProviderQuotaExhausted):
            raise last_limit
        if last_limit is not None:
            return last_limit
        # The last ready backup cooled down after the slot holder yielded to it.
        raise _ProviderQuotaExhausted(
            f"{name}:{target_model}",
            CLIResult("rate_limited", 1, "", "No panel provider remains ready", 0, [], quota_kind="window_cooldown"),
        )

    def _guided_launch_selection(self, run_id: str) -> dict[str, Any]:
        """Payload of the run's latest ``guided_launch_selection`` event; {} when absent or unreadable."""
        return next(self._launch_selections(run_id), {})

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

    def _register_full_regression(self, run_id: str, plan: PlanDAG, rfc_text: str) -> None:
        """Normalize only new VibeBaton plans, preserving bound identities and explicit runner flags."""
        if not has_regression_runner(self.repo_path):
            return
        bound = {cmd for binding in plan.criterion_bindings for cmd in binding.gate_commands}
        confirmed = evidence._confirmed_bindings(self.store.get_events(run_id, limit=-1))
        bound.update(cmd for b in confirmed.values() for cmd in b["gate_commands"])
        self._normalize_regression(self.repo_path, plan, bound, rfc_text)

    @staticmethod
    def _normalize_regression(repo: Path, plan: PlanDAG, bound: set[str], rfc_text: str) -> None:
        criteria = evidence.acceptance_criteria(rfc_text)
        for milestone in plan.milestones:
            for task in milestone.tasks:
                if task.verify_cmd and inspect_regression(task.verify_cmd, repo)[0] in ("full", "standalone"):
                    raise SchemaValidationError(f"{task.id}: name only relevant tests in verify_cmd; "
                                                f"use {STUDIO_MILESTONE} in milestone gate_commands")
            full = {cmd: flags for cmd in milestone.gate_commands
                    for kind, _, flags in [inspect_regression(cmd, repo)] if kind == "full"}
            preserve = {cmd for cmd, flags in full.items() if flags or cmd in bound
                        or any(evidence._cites_command(ac["text"], cmd) for ac in criteria)}
            commands = []
            for cmd in milestone.gate_commands:
                if cmd in full:
                    if preserve and cmd not in preserve:
                        continue
                    cmd = cmd if preserve else STUDIO_MILESTONE
                    if cmd in commands:
                        continue
                commands.append(cmd)
            milestone.gate_commands = commands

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
                self._register_full_regression(run_id, plan, rfc_text)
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
                    self._register_full_regression(run_id, plan, rfc_text)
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

        await self._fail_run(
            run_id, f"Planning failed: {last_err}", title="Planning failed",
            action_hint="Inspect the planner output and the RFC.",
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
        for row in self.store.get_tasks(run_id, milestone_id=milestone.id):
            # An approval that was not bound to the request in the ledger left the task here without an answer.
            if row["status"] == TaskStatus.PENDING and self.store.unanswered_request(NodeKey(run_id, "task", row["id"])):
                self.store.update_task(run_id, row["id"], status=TaskStatus.WAITING_HUMAN)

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
                        halted_ids -= {
                            tid for tid in halted_ids
                            if db_tasks.get(tid, {}).get("status") in (
                                TaskStatus.RUNNING.value, TaskStatus.GATE_CHECKING.value, TaskStatus.REVIEWING.value,
                            )
                        }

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
                            # Ask for the same request again. The approval of a plain question does not settle it.
                            if self.store.reopen_declined_wait(run_id, milestone.id, tid):
                                continue
                            request = self.store.unanswered_request(NodeKey(run_id, "task", tid))
                            asked = self.store.waiting_decision_payloads(run_id).get(request.decision_id, {}) if request else {}
                            self.store.open_decision(
                                run_id, "task_scope_amendment" if request and request.kind == "amendment" else "general",
                                milestone.id, tid, request.request.candidate.candidate_sha if request else None,
                                prompt=task["last_error"], reason=asked.get("reason"))
                    self.store.set_waiting_human_prompt(run_id, human_prompt)
                    for tid in task_ids:
                        await self._notify_decision(run_id, milestone.id, human_prompt, task_id=tid)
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
                        await self._fail_run(
                            run_id, f"Milestone {milestone.id}: tasks still failed: {', '.join(remaining)}",
                            milestone_id=milestone.id,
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
                    await self._fail_run(
                        run_id, summary, title="Milestone DAG deadlock", milestone_id=milestone.id,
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
                if not self.store.is_stop_requested(run_id) and not self._phase_stopped(run_id):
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

    def _create_fresh_takeover(self, worktree_dir: Path, branch_name: str, start_point: str) -> None:
        expected_sha = resolve_ref_sha(self.repo_path, start_point)
        git_ops.create_fresh_branch(self.repo_path, branch_name, expected_sha)
        try:
            git_ops.create_takeover_worktree(self.repo_path, worktree_dir, branch_name,
                                             worktree_settings=self.cfg.worktree)
        except BaseException:
            with suppress(GitError, OSError):
                _run_git(self.repo_path, ["update-ref", "--no-deref", "-d", f"refs/heads/{branch_name}", expected_sha],
                         check=False)
            raise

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
        known = stored or prepared
        incoming = bool(obligation and (not known or known.cycle != obligation["retry_event_id"]))
        cycle = rr.node_cycle(events, task_key) if repair_v1 else 0
        fresh = rr.latest_restart(events, task_key, cycle) if repair_v1 else 0
        if stored and cycle > stored.cycle and not obligation:
            retry = next(event for event in events if event["id"] == cycle)
            incoming = evidence._payload(retry).get("separation_redo") is True
        if obligation and fresh == cycle:
            branch_name += "-handoff-" + str(obligation["retry_event_id"])
            worktree_dir = worktree_dir.with_name(f"handoff-{spec.id.lower()}-{obligation['retry_event_id']}")
        elif fresh:
            # Retain the previous checkout, including any rejected or interrupted worker's unsealed draft.
            branch_name += "-retry-" + str(fresh)
            worktree_dir = worktree_dir.with_name(worktree_dir.name + "-retry-" + str(fresh))
        restart = bool(known and not incoming)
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

        def seal_writer() -> rr.Candidate:
            try:
                commit_worktree_changes(worktree_dir, f"baton({spec.id}): {spec.title}",
                                        base_ref=task_base, allowed_paths=allowed_paths)
            except GitError as exc:
                raise _TaskCommitError(str(exc)) from exc
            sealed = rr.Candidate(task_key, cycle, uuid.uuid4().hex, task_base, resolve_ref_sha(worktree_dir, "HEAD"),
                                  _run_git(worktree_dir, ["rev-parse", "HEAD^{tree}"]).stdout.strip())
            if git_ops.check_sealed_candidate(worktree_dir, sealed) != "refs/heads/" + branch_name:
                raise GitError("Task branch changed before validation")
            return sealed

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
            phase = repair_v1 and self.store.unattended_snapshot(run_id) is not None
            parked = next((e for e in reversed(events) if e["kind"] in ("phase_task_sealed", "phase_task_heal")
                           and e["task_id"] == spec.id and e["id"] > fresh), None) if repair_v1 else None
            writer_returned = resume_writer = False
            if parked and parked["kind"] == "phase_task_sealed":
                state = rr.decode_state(parked["payload_json"])
                if state.node != task_key or state.cycle != cycle or state.review_required or duty.sources:
                    raise RepairStopped("stale_phase_candidate")
                git_ops.restore_candidate_checkout(self.repo_path, worktree_dir, branch_name, state.candidate,
                                                   self.cfg.worktree)
                restart = True
                # _finish_v1_task reindexes any required gate receipts before merge.
                return await self._finish_v1_task(
                    state, evidence.GateEvidence(state.gate_suite, (), {}), spec, worktree_dir, branch_name,
                    milestone_id, milestone_branch, overrides, current_role, "", start_time, plan, allowed_paths)
            async with self._merge_lock:
                if parked:
                    saved = evidence._payload(parked)
                    state = rr.decode_state(json.dumps(saved["state"]))
                    if (state.node != task_key or state.cycle != cycle or saved["attempt"] != attempt
                            or parked["milestone_id"] != milestone_id or saved["command"] != spec.verify_cmd
                            or any(e["task_id"] == spec.id and e["kind"] == "role_invoked"
                                   for e in events if e["id"] > parked["id"])):
                        raise RepairStopped("stale_phase_candidate")
                    git_ops.restore_candidate_checkout(self.repo_path, worktree_dir, branch_name, state.candidate,
                                                       self.cfg.worktree)
                    duty = replace(duty, sources=duty.sources + state.duty.sources,
                                   takeover_reason=state.duty.takeover_reason or duty.takeover_reason)
                    feedback_context = saved["feedback"]
                    resume_writer = saved.get("resume_writer", False)
                    self_heal_count = saved["self_heal_count"]
                    tried_targets.update(tuple(t) for t in saved["tried"])
                    pending_step = saved["pending_step"]
                    pending_escalation = saved["pending_escalation"]
                    step_up_target = tuple(saved["target"]) if saved["target"] else None
                    if pending_escalation:
                        escalated = escalated_in_retry = review_after_escalation = True
                        current_role = spec.escalate_role
                elif obligation:
                    if stored:
                        git_ops.check_candidate_ref(self.repo_path, stored.candidate)
                        stored = self._drop_lost_merge(stored, cycle)
                        if stored.merge_intent:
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
                        self._create_fresh_takeover(worktree_dir, branch_name, sha)
                elif repair_v1:
                    # Never let the legacy checkout reset an unregistered, interrupted first writer.
                    if os.path.lexists(worktree_dir) or git_ops._branch_exists(self.repo_path, branch_name):
                        raise RepairStopped("unregistered_task_checkout")
                    calls = set()
                    completed_input = False
                    for event in events:
                        # Earlier calls belong to a checkout this one never touches.
                        if (event["task_id"] != spec.id or event["id"] <= fresh
                                or event["kind"] not in ("role_invoked", "role_completed")):
                            continue
                        payload = evidence._payload(event)
                        if payload.get("purpose") != "task_execute":
                            continue
                        if event["kind"] == "role_invoked":
                            calls.add(payload.get("call_id"))
                        else:
                            calls.discard(payload.get("call_id"))
                            if payload.get("status") == "ok":
                                completed_input = True
                    if calls or completed_input:
                        raise RepairStopped("unconfirmed_task_dispatch")
                    self._create_fresh_takeover(worktree_dir, branch_name, milestone_branch)
                else:
                    create_worktree(
                        self.repo_path, worktree_dir, branch_name, start_point=milestone_branch,
                        worktree_settings=self.cfg.worktree,
                    )
                created_checkout = True
                task_base = (state.candidate.base_sha if parked else
                             resolve_ref_sha(worktree_dir, "HEAD") if repair_v1 else milestone_branch)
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
            candidate = None
            while True:
                # Every retry, step-up and takeover rejoins here before allocating a writer.
                if phase:
                    await wait_for_settlement(self.store, run_id, self._phase_calls)
                if (phase and self._phase_stopped(run_id)) or (repair_v1 and self._waiting_sibling(run_id, spec.id)):
                    if writer_returned or resume_writer:
                        candidate = candidate or seal_writer()
                        git_ops.seal_candidate_ref(self.repo_path, candidate)
                        retain_failed_writer = True
                        state = rr.NodeState(task_key, cycle, max_rejects, candidate, duty=duty)
                        self.store.log_event(
                            run_id, "phase_task_heal", task_id=spec.id, milestone_id=milestone_id,
                            payload=dict(state=asdict(state), attempt=attempt, command=spec.verify_cmd,
                                         resume_writer=resume_writer,
                                         feedback=feedback_context, self_heal_count=self_heal_count,
                                         tried=sorted(tried_targets), target=step_up_target,
                                         pending_step=pending_step, pending_escalation=pending_escalation))
                    raise RunLimitPause()
                next_attempt = attempt if resume_writer else attempt + 1
                candidate = None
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

                update = dict(status=TaskStatus.RUNNING, attempts=next_attempt, current_role=current_role,
                              self_heal_count=self_heal_count, review_reject_count=review_reject_count,
                              escalated=int(escalated), spec_json=json.dumps(spec.to_dict(), ensure_ascii=False))
                allocation_payload = dict(task_id=spec.id, provider=provider, model=model, reason=reason,
                                          budget_profile=cfg.policies.budget_profile, pinned=spec.pinned)
                if scene_id is not None:
                    allocation_payload.update(scene=scene_id, domain=domain)
                event = dict(task_id=spec.id, milestone_id=milestone_id, payload=allocation_payload,
                             message=f"Allocated {spec.id} to {spec.assigned_model}")
                if not phase:
                    attempt = next_attempt
                    self.store.update_task(run_id, spec.id, **update)
                    self.store.log_event(run_id, "task_allocated", **event)
                elif not resume_writer:
                    self._phase_allocations[run_id, spec.id] = update, event
                try:
                    res, actor = await self._invoke_role(
                        run_id=run_id,
                        role_name=current_role,
                        prompt=task_prompt,
                        workdir=worktree_dir,
                        artifact_key=f"{spec.id}_exec_{next_attempt}",
                        model_overrides=dispatch_overrides,
                        task_id=spec.id,
                        milestone_id=milestone_id,
                        preferred=exec_specs,
                        candidate_predicate=self._separation_guard(
                            run_id, spec.id, milestone_id, "escalate" if step_up_target or pending_step else
                            "expert" if escalated or pending_escalation else "repair" if next_attempt > 1 else "execute"),
                        **({"recover_lineup_cli_errors": True} if snapshot else {}),
                    )
                except RunLimitPause:
                    if not phase or not self._phase_stopped(run_id):
                        raise
                    # A cooldown or fallback continues the paid logical write after a restart.
                    resume_writer = (run_id, spec.id) not in self._phase_allocations
                    continue
                finally:
                    if phase and self._phase_allocations.pop((run_id, spec.id), None) is None:
                        attempt = next_attempt
                writer_returned = True  # A resumed writer can finish without incrementing the attempt.
                resume_writer = False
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
                    # A paid writer needs a sealed candidate before the next
                    # review can pause. An ordinary user pause still wins.
                    if not self._waiting_sibling(run_id, spec.id):
                        self._check_repair_control(run_id, settling=True)
                    self.store.update_task(run_id, spec.id, status=TaskStatus.GATE_CHECKING)
                    # Even an unchanged HEAD must run its first gate on a sealed, isolated checkout.
                    candidate = seal_writer()
                    candidate_sha = candidate.candidate_sha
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
                        if (repair_v1 and not out_of_scope and gate_res.results and gate_res.results[-1].exit_code != 124
                                and await self._budget_decision(task_key, milestone_id, candidate_sha)):
                            self.store.log_event(run_id, "repair_stopped", task_id=spec.id, milestone_id=milestone_id,
                                                 payload=dict(reason="budget_exhausted", cycle=cycle, target_id=spec.id,
                                                              node_kind="task", self_heal_count=self_heal_count))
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
                                + _json_markdown_fence(verdict.rework_dict())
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
                        review_json = _json_markdown_fence(verdict.rework_dict())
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
                    except _ProviderQuotaExhausted as exc:
                        if getattr(exc, "category", None) == rs.ERROR_UNSATISFIABLE:
                            raise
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
                                + _json_markdown_fence(verdict.rework_dict())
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
                        commit_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{milestone_branch}"),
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
            if repair_v1 and (str(exc) in ("unconfirmed_task_dispatch", "unregistered_task_checkout",
                                          "occupied_handoff_checkout", "unsettled_handoff_input")
                              or (str(exc) != "budget_exhausted" and not isinstance(exc, RepairGateFailed)
                                  and self.store.unattended_snapshot(run_id))):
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
                self.store.update_task(run_id, spec.id, attempts=max(0, attempt - 1))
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
            if getattr(exc, "category", None) == rs.ERROR_UNSATISFIABLE:
                active = self.store.get_repair_state(task_key)
                candidate_sha = active.candidate.candidate_sha if active else resolve_ref_sha(worktree_dir, "HEAD")
            if isinstance(exc, MergeConflictError):
                kind = "merge_conflict"
                candidate_sha = scene_candidate_sha or resolve_ref_sha(worktree_dir, "HEAD")
                self.store.log_event(run_id, "git_error", task_id=spec.id, message=str(exc))
            self.effective_approval_policy(run_id)
            prompt = str(exc)
            if type(exc) is _ProviderQuotaExhausted and self.store.unattended_snapshot(run_id):
                prompt = exc.parking_reason("执行")
            self.store.open_decision(
                run_id, kind, milestone_id, spec.id, candidate_sha, prompt=prompt,
                reason=getattr(exc, "category", None),
                duration_sec=time.monotonic() - start_time,
            )
            return False
        except GitError as exc:
            error_text = str(exc)
            if repair_v1 and self.store.unattended_snapshot(run_id):
                self.store.log_event(run_id, "repair_stopped", task_id=spec.id, milestone_id=milestone_id,
                                     payload={"reason": "git_error", "cycle": cycle, "target_id": spec.id})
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
                row = self.store.get_task(run_id, spec.id)
                passed = repair_v1 and row["status"] == TaskStatus.PASSED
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
                if passed and row["branch_name"].startswith("baton/recheck/"):  # resumed after merging parallel work
                    remove_worktree(self.repo_path, Path(row["worktree_path"]), branch_name=row["branch_name"],
                                    worktree_settings=self.cfg.worktree)
            except (GitError, OSError) as exc:
                # A leftover process can hold the directory on Windows; the task outcome stands.
                self.store.log_event(
                    run_id, "worktree_cleanup_warning", task_id=spec.id,
                    message=f"Could not remove worktree {worktree_dir}: {(str(exc).strip().splitlines() or [''])[0]}",
                )

    def _drop_lost_merge(self, state: rr.NodeState, cycle: int) -> rr.NodeState:
        """The engine stopped between recording a merge and carrying it out. Its candidate is merged anew.

        The merge of a milestone repair is kept and carried out as recorded, unless a retry gave up that repair.
        """
        intent = state.merge_intent
        if (not intent or intent.path == rr.MergePath.INTERNAL and state.cycle == cycle
                or not git_ops.merge_pending(self.repo_path, intent)):
            return state
        return self.store.drop_merge_intent(state)

    def _settle_retried_repair(self, state: rr.NodeState) -> rr.NodeState:
        """Close a repair without a usable result once its node is explicitly retried or handed back."""
        node = state.node
        mid = (node.target_id if node.node_kind == "milestone"
               else self.store.get_task(node.run_id, node.target_id)["milestone_id"])
        return self.store.get_repair_state(node) if self.store.finish_failed_repair(state, mid) else state

    async def _review_retried_task(self, state: rr.NodeState, finish: dict[str, Any]) -> bool:
        """A retry of a task whose review never finished keeps its commit and renews the gates and the review, if any."""
        spec, workdir = finish["spec"], finish["workdir"]
        gates = await self.validate_candidate(state.candidate, workdir)
        if not state.review_required:
            return await self._finish_v1_task(replace(state, gate_suite=gates.suite), gates, **finish)
        state, sample = self._queue_returned_review(state, state.candidate, spec, workdir, gates)
        return await self._finish_v1_task(state, gates, **finish, resume=sample)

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

    async def _apply_milestone_fix(
        self, *, run_id: str, milestone: MilestoneSpec, milestone_branch: str, fix_branch: str,
        workdir: Path, fix_round: int, feedback: str, deferrals: list[dict[str, Any]], overrides: dict[str, str],
        amendment_remediation: bool, active: rr.NodeState | None = None, resume_attempts: int = 0,
    ) -> bool | evidence.ReviewSample | rr.ScopeRequest:
        if self.store.repair_contract(run_id) == Contract.V1 and (
                not active or active.node != NodeKey(run_id, "milestone", milestone.id)
                or self.store.get_repair_state(active.node) != active or active.merge_intent):
            raise RepairStopped("stale_milestone_state")
        if active and active.unresolved and feedback:
            active = self.store.reopen_integrated_repair(active)
        if active and rr.repair_trigger(active):
            return await self.run_scoped_repair(active.node, workdir, max_chars=256_000, gate_failure=feedback,
                                                regression=self._task_regression(active),
                                                integration=(fix_branch, milestone_branch))
        round_zero = fix_round == 0
        if active and ((active.pending and active.pending.kind != "amendment")
                       or (not resume_attempts and amendment_remediation != bool(active.pending))
                       or round_zero and (active.pending or active.reviews or active.rounds or not deferrals)):
            raise RepairStopped("invalid_milestone_fix")
        deferral_ids = [item["deferral_id"] for item in deferrals]
        label = "Scope Deferral Integration" if round_zero else "Remediation"
        deferral_section = (
            "## Open scope deferrals\n" + _json_markdown_fence(deferrals) + "\n\n"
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
        writers = partial(self._milestone_targets, offset=resume_attempts)
        if active:
            primary = writers(active, events)[0]
            overrides = {**overrides, "critical_executor": primary.provider + ":" + primary.spec}
        elif retry_model and retry_model.partition(":")[0] in self.cfg.providers:
            overrides = {**overrides, "critical_executor": retry_model}
        elif fix_model and fix_model.partition(":")[0] in self.cfg.providers:
            overrides = {**overrides, "critical_executor": fix_model}
        gates_hint = "\n".join(f"- `{cmd}`" for cmd in (milestone.gate_commands or [])) or "- None"
        prompt = (
            f"# Milestone {label}: {milestone.id} — {milestone.title}\n\n"
            "Fix the blocking issues and any open scope deferrals directly in this milestone worktree. "
            "You may modify any repository path needed by the existing RFC. Add regression tests. "
            "Reproduce each failure and run only the tests that cover your changes. Do not run the full suite: "
            "the engine runs every milestone gate on your result.\n\n"
            f"{deferral_section}"
            f"{retry_section}"
            f"## Blocking Feedback\n{feedback}\n\n"
            f"## Milestone Gate Commands (run by the engine)\n{gates_hint}\n"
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
        item = rr.registered_dispatch(active) if resume_attempts else None
        attempt = resume_attempts

        wait_deadline = None

        def reselect(provider: str, model: str, *, waiting: bool) -> list[dict[str, Any]]:
            nonlocal wait_deadline
            self._check_repair_control(run_id)
            fresh = self.store.get_events(run_id, limit=-1)
            if (dispatch_config is not self.cfg
                    or any(e["kind"] == "failure_retried" and e["id"] > events[-1]["id"] for e in fresh)):
                raise RepairStopped("milestone_context_changed")
            target = rr.RepairTarget.from_spec("critical_executor", provider, model)
            eligible = writers(active, fresh)
            selected = target if target in eligible else eligible[0]
            remaining = self.store.get_provider_cooldown(selected.provider)
            if waiting or remaining > 0:
                now = time.monotonic()
                if wait_deadline is None:
                    wait_deadline = now + dispatch_config.policies.max_quota_sleep_sec
                if remaining and now + remaining > wait_deadline + 0.01:
                    raise self._quota_stop([selected]) or RepairStopped("milestone_cooldown_exceeded")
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
                milestone_targets=(lambda: writers(active, self.store.get_events(run_id, limit=-1)))
                                  if active else None,
                milestone_wake=wake if active else None,
                candidate_predicate=self._separation_guard(
                    run_id, None, milestone.id, "round0_repair" if round_zero else "repair"),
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
                if round_zero:
                    self.store.integrate_milestone_writer(run_id, milestone.id, resolve_ref_sha(self.repo_path, milestone_branch))
                else:
                    self.store.log_event(
                        run_id, "milestone_fix_applied", actor=fix_actor, milestone_id=milestone.id,
                        message=f"Applied remediation round {fix_round} onto {milestone_branch}",
                        payload={"round": fix_round, "commit_sha": resolve_ref_sha(self.repo_path, milestone_branch)},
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
        except _ProviderQuotaExhausted as exc:
            if not active or type(exc) not in (_ProviderQuotaExhausted, _RepairersLimited):
                raise
            outcome = "rate_limited"
            clean = self._unchanged(lambda: git_ops.check_sealed_candidate(workdir, active.candidate))
            raise self._quota_stop(
                writers(active, self.store.get_events(run_id, limit=-1), everyone=True),
                last=getattr(exc, "actor", "").partition(":")[0], unfinished=not clean) or exc
        finally:
            if round_zero:
                self.store.log_event(
                    run_id, "scope_deferred_fix_finished", actor=fix_actor, milestone_id=milestone.id,
                    message=f"Milestone {milestone.id} scope deferral integration {outcome}",
                    payload={"round": 0, "deferral_ids": deferral_ids, "status": outcome},
                )
            if active and attempt and item and outcome in ("auth_expired", *_REPAIR_NOT_STARTED):
                self.store.void_unstarted_milestone(active, outcome)
            elif (not active or round_zero) and outcome in ("auth_expired", "gate_environment_error") or (
                    active and round_zero and outcome == "rate_limited"):  # integrate the deferrals after the approval
                reason = {"auth_expired": "authentication expired", "rate_limited": "the quota ran out"}.get(
                    outcome, "a gate command could not start")
                self.store.log_event(
                    run_id, "milestone_fix_round_voided", milestone_id=milestone.id,
                    message=f"Voided milestone fix round {fix_round} after {reason}",
                    payload={"round": fix_round},
                )

    @staticmethod
    def _milestone_review_feedback(review: dict[str, Any], rfc_text: str) -> str:
        review = {k: v for k, v in review.items() if k not in ("known_limitations", "downgraded_from")}
        feedback = _json_markdown_fence(review)
        if review.get("verdict") == VerdictKind.PLAN_AMENDMENT:
            return (
                "Resolve blockers within the existing RFC. Preserve its requirements and approval scope.\n\n"
                f"## Master RFC\n{rfc_text}\n\n{feedback}"
            )
        return feedback

    async def _ask_amendment(self, state: rr.NodeState, changes_rfc: bool | None = None) -> bool:
        """Put the plan change of the last review to the person, again after a refusal. True if the policy allows it."""
        run_id, review = state.node.run_id, state.reviews[-1].review
        prompt = review.escalate_reason or review.summary
        self.effective_approval_policy(run_id)
        if self.store.milestone_amendment(state, prompt, changes_rfc=changes_rfc):
            return True
        if self.store.unattended_snapshot(run_id):
            await self._emit_attention(run_id, "waiting_human", "warning", "里程碑修订待确认", prompt,
                                       "请在 Studio 核对修订内容并决定是否批准。", milestone_id=state.node.target_id)
        return False

    async def _wait_for_milestone_amendment(
        self, run_id: str, milestone_id: str, branch: str, prompt: str, *, verdict: ReviewVerdict | None = None,
    ) -> None:
        self.effective_approval_policy(run_id)
        if self.store.wait_for_milestone_amendment(
            run_id, milestone_id, prompt, review=verdict.to_dict() if verdict is not None else None,
            reviewer=verdict.reviewer if verdict is not None else "engine",
            candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{branch}"),
        ):
            await self._notify_decision(run_id, milestone_id, prompt, extra={"decision_kind": "milestone_amendment"})

    def _milestone_checkout(self, run_id: str, mid: str, cycle: int, events: list[dict]) -> tuple[Path, str]:
        """An interrupted merge still belongs to the checkout of the cycle that recorded it."""
        suffix = ""
        if cycle and self.store.repair_contract(run_id) == Contract.V1:
            event = next((e for e in events if e["id"] == cycle), None)
            if not event or not rr.RetryScope.from_event(event).retries(NodeKey(run_id, "milestone", mid)):
                raise RepairStopped("unknown_milestone_cycle")
            suffix = ("-h" if evidence._payload(event).get("mode") == "handoff" else "-r") + str(cycle)
        name = mid.lower() + suffix
        return self._worktree_root() / run_id[-6:] / ("_ms_" + name), f"baton/{run_id[-6:]}/ms-{name}"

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
        events = self.store.get_events(run_id, limit=-1)
        for event in events:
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

        review_wt, fix_branch = self._milestone_checkout(run_id, milestone.id, latest_retry_id, events)
        while True:
            if await self._stop_if_paused(self.store.get_run(run_id)):
                return False
            if question := self.store.reopen_declined_wait(run_id, milestone.id):
                await self._notify_decision(run_id, milestone.id, question)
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
                        git_ops.release_milestone_branch(self.repo_path, milestone_branch)
                        return await self._review_milestone_candidate(
                            run_id, milestone, milestone_branch, dev_branch, overrides, review_wt, fix_branch, round_zero)
                    except (RepairStopped, SchemaValidationError, GitError) as exc:
                        if isinstance(exc, MergeConflictError):
                            raise
                        if isinstance(exc, RepairGateFailed) and exc.suite.environment_error:
                            raise _GateEnvironmentError(exc.suite.results[-1].command, exc.suite.environment_error) from exc
                        self.store.log_event(run_id, "milestone_blocked", milestone_id=milestone.id, message=str(exc)[:500])
                        if str(exc) != "budget_exhausted" and self.store.unattended_snapshot(run_id):
                            self.store.log_event(run_id, "repair_stopped", milestone_id=milestone.id,
                                                 payload={"reason": str(exc)[:128], "target_id": milestone.id})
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
                prompt = str(exc)
                if type(exc) is _ProviderQuotaExhausted and self.store.unattended_snapshot(run_id):
                    prompt = exc.parking_reason("执行")
                await self._request_human_decision(
                    run_id, milestone.id, prompt, kind="merge_conflict" if conflict else "general",
                    candidate_sha=resolve_ref_sha(self.repo_path, f"refs/heads/{branch}"),
                    reason=getattr(exc, "category", None),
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
                f"{_json_markdown_fence(pending_scope_deferrals)}\n\n"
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
            candidate_predicate=self._separation_guard(run_id, task_id, milestone_id),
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
