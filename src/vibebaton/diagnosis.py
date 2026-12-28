"""Read-only diagnosis of a FAILED run and a follow-up chat about it.

Facts come only from the run record. The diagnosing model runs once in a disposable read-only
checkout and may only *propose* an action; the proposal passes the same validators as a human
retry before anyone sees it as an option. Every model call is metered as ``failure_diagnostician``
and checked against the run's ``[limits]`` before dispatch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TypedDict

from .approval_policy import ApprovalPolicy, validate_idempotency_key
from .cli_runner import CLIResult, format_command_template, interrupted_cli_usage, invoke_provider
from .config import BatonConfig, ProviderConfig
from .db import FailureSnapshot, RunTerminalError, StateStore, run_directory
from .evidence import ReviewEvidence, _payload, _read_bounded, gate_receipts, read_rfc_snapshot
from .git_ops import GitError, _git_paths, _matches_any_glob, resolve_ref_sha
from .guided_session import load_session
from .model_speed import split_speed, with_speed
from .panel_isolation import IsolationError, prepare_isolated_worktree, read_only_cli_flags, reset_and_remove, tree_is_dirty
from .report import compute_run_limit_state
from .review_repair import Contract, NodeKey, NodeState, compatibility_projection, node_cycle
from .schemas import RunLimitPause, RunStatus, TaskStatus, is_worktree_id
from .unattended import SNAPSHOT_EVENT
from .unattended_meter import completion_payload, invoke_with_receipt, interruption_kind, is_launch_rejection

_LOGGER = logging.getLogger(__name__)

ROLE = "failure_diagnostician"
CATEGORIES = ("transient", "deterministic", "undetermined")
ACTION_KINDS = ("retry", "retry_with_scope", "retry_with_gate_timeout", "stop_and_replan", "none")
DEFAULT_GATE_TIMEOUT_SEC = 1800
MAX_GATE_TIMEOUT_SEC = 7200
MAX_ADD_PATHS = 10
MAX_NOTE_CHARS = 4000
MAX_ROOT_CAUSE_CHARS = 300
MAX_CHAT_MESSAGE_CHARS = 4000
_MAX_RESULT_BYTES = 2 * 1024 * 1024
_MAX_CHAT_BYTES = 4 * 1024 * 1024
_COMMIT_DIFF_HEAD_CHARS = 4000
_READ_ONLY_SCOPE_INSTRUCTION = (
    "只读当前工作目录内的文件。证据里的路径都相对于仓库根目录；不要去读其他位置的绝对路径。"
)
_PATH_SEGMENT_RE = r"""[^/\\\s"'`<>|?*,;]+"""
_PATH_TAIL_RE = r"""[^\s"'`<>|?*;,():]*"""
_BARE_WORKTREE_END_RE = r"""(?=$|[\s"'`<>()\[\]{},:;!?]|\.(?=\s|$))"""
EXPRESSION_STYLE_OPTIONS = {
    "tone": ("direct", "friendly", "strict"),
    "clarity": ("plain", "balanced", "technical"),
    "structure": ("bullets", "compact", "detailed"),
}
# Mirrors DEFAULT_EXPRESSION_STYLE in web/src/lib/expressionStyle.ts.
DEFAULT_EXPRESSION_STYLE = {"tone": "direct", "clarity": "plain", "structure": "bullets"}

STARTED = "failure_diagnosis_started"
COMPLETED = "failure_diagnosis_completed"
FAILED = "failure_diagnosis_failed"
SKIPPED = "failure_diagnosis_skipped"
CHAT_TURN = "failure_chat_turn"
SCOPE_EXTENDED = "task_scope_extended"
GATE_TIMEOUT_EXTENDED = "gate_timeout_extended"
AUTO_APPLY_SKIPPED = "failure_auto_apply_skipped"
AUTO_APPLY_SETTING = "diagnosis.auto_apply"
NOTE_SOURCES = ("human", "diagnosis")
# The actions the engine may take on its own, each under its own precondition (see auto_apply_plan).
AUTO_APPLICABLE = ("retry", "retry_with_scope", "retry_with_gate_timeout")
# The wording of the manual allowed_paths fix of run-20261204-181955-26e68a.
SCOPE_RULE = (
    "Update them only where this task's required behavior makes an assertion obsolete; "
    "never weaken or delete assertions to hide a regression."
)

# Same preference as brainstorm._provider_dispatch after the Guided L0 selection.
_ROLE_ORDER = ("brainstorm_and_final_gate", "tactical_planner", "milestone_reviewer", "critical_executor")
# A diagnosis with no outcome event after this long is treated as interrupted.
_STALE_AFTER_SEC = 4 * 3600
_GLOB_CHARS = set("*?[]{}")
_JSON_BLOCK = re.compile(r"```json[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.S | re.I)
_STALLED_REMEDIATION = re.compile(r"^Milestone .+ CLI failed \((stalled|timeout)\):")
_STYLE_TEXT = {
    "tone": {
        "direct": "Direct: state the conclusion first, no pleasantries.",
        "friendly": "Friendly: warm and encouraging, still precise.",
        "strict": "Strict: formal and exact; flag every uncertainty.",
    },
    "clarity": {
        "plain": "Plain: explain for a non-specialist owner; avoid jargon or explain it.",
        "balanced": "Balanced: some technical terms, briefly explained.",
        "technical": "Technical: precise engineering language for a developer.",
    },
    "structure": {
        "bullets": "Bullets: short headed sections with bullet lists.",
        "compact": "Compact: a few short paragraphs, no long lists.",
        "detailed": "Detailed: full sections with reasoning and evidence.",
    },
}
_CHAT_LOCKS_LOCK = threading.Lock()
_CHAT_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}

CliExecutor = Callable[..., Awaitable[CLIResult]]


class DiagnosisError(ValueError):
    """A rejected request or proposal; ``code`` names the rule it broke."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class DiagnosisSkipped(Exception):
    """No model was called. A competing start leaves the winning request's events untouched."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class DiagnosisStart:
    run_id: str
    diagnosis_id: str
    number: int
    trigger: str
    target: dict[str, Any]
    failure_epoch: int
    locale: str
    expression_style: dict[str, str]
    facts: dict[str, Any]
    unattended: bool = False


# ----------------------------------------------------------------------
# Deterministic facts and signals
# ----------------------------------------------------------------------


class _MilestoneReview(TypedDict):
    verdict: str | None
    summary: str
    blocking_issues: list[Any]
    fix_round: int | None
    current_epoch: bool


class _ReviewRejection(TypedDict):
    event_id: int
    actor: str
    message: str


_FixOutcome = Literal["applied", "error", "voided", "unknown"]
_FIX_OUTCOMES: dict[str, _FixOutcome] = {
    "milestone_fix_applied": "applied",
    "milestone_fix_error": "error",
    "milestone_fix_round_voided": "voided",
}


class _MilestoneFixRound(TypedDict):
    round: int | None
    outcome: _FixOutcome
    actor: str | None
    message: str | None


class _MilestoneFailureFacts(TypedDict):
    latest_review: _MilestoneReview | None
    last_fix_artifact_key: str | None
    review_rejections: list[_ReviewRejection]
    fix_rounds: list[_MilestoneFixRound]


def failure_epoch(events: Iterable[dict[str, Any]]) -> int:
    """How many retries came before the current failure (0 for the first failure)."""
    return sum(1 for event in events if event.get("kind") == "failure_retried")


def _epoch_start_id(events: list[dict[str, Any]]) -> int:
    return max((int(e["id"]) for e in events if e.get("kind") == "failure_retried"), default=0)


def _retry_targets(payload: Mapping[str, Any], key: str) -> list[str]:
    value = payload.get(key)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def node_retry(events: Iterable[dict[str, Any]], node_kind: str, target_id: str) -> tuple[int, dict[str, Any]]:
    """The latest ``failure_retried`` that explicitly retried this node, as (event ID, payload), else (0, {}).

    Retries of sibling nodes and schedule-only reopenings of a parent milestone do not count,
    so retrying one task never truncates another node's history or budget. A record without
    any target list predates per-node targets and counts as a retry of the whole run.
    """
    key = "task_ids" if node_kind == "task" else "milestone_ids"
    found: tuple[int, dict[str, Any]] = (0, {})
    for event in events:
        if event.get("kind") == "failure_retried":
            payload = _payload(event)
            untargeted = "task_ids" not in payload and "milestone_ids" not in payload
            if untargeted or target_id in _retry_targets(payload, key):
                found = (int(event["id"]), payload)
    return found


def _overlay_retry(events: Iterable[dict[str, Any]], node_kind: str, target_id: str) -> dict[str, Any]:
    """The retry whose note and model still apply to this node, else {}.

    A later targeted retry of other tasks leaves them in place. A later whole-run (legacy form)
    retry that does not name the node ends them, as before targeted retries existed. An approval
    goes on with them, but no longer with the model once the node was given another writer.
    """
    key, field = ("task_ids", "execute_model") if node_kind == "task" else ("milestone_ids", "fix_model")
    found: dict[str, Any] = {}
    writer = at_retry = None
    for event in events:
        if event.get("kind") == "node_model_updated":
            payload = _payload(event)
            if (payload.get("node_kind"), payload.get("target_id")) == (node_kind, target_id):
                writer = payload.get(field)
        elif event.get("kind") == "failure_retried":
            payload = _payload(event)
            if "decision_id" in payload and not payload.get("separation_redo"):
                found = found if writer == at_retry else {**found, "retry_model": None}
            elif target_id in _retry_targets(payload, key):
                found, at_retry = payload, writer
            elif "reopened_milestone_ids" not in payload and "decision_id" not in payload:
                found = {}
    return found


def node_events(events: list[dict[str, Any]], node_kind: str, target_id: str) -> list[dict[str, Any]]:
    """Every event after this node's own latest explicit retry: the node's current cycle."""
    start = node_retry(events, node_kind, target_id)[0]
    return [event for event in events if int(event["id"]) > start]


def targeted_retry(events: list[dict[str, Any]], milestone_id: str) -> tuple[str, ...] | None:
    """The persisted task selection when the latest retry reopened this milestone for selected tasks only."""
    retry = _requested_retry(events)
    if "retry_task_ids" not in retry or milestone_id not in _retry_targets(retry, "reopened_milestone_ids"):
        return None
    return tuple(_retry_targets(retry, "task_ids"))


def added_paths(events: Iterable[dict[str, Any]], task_id: str) -> list[str]:
    """Every file a retry added to the task's allowed_paths, oldest first."""
    paths: list[str] = []
    for event in events:
        payload = _payload(event) if event.get("kind") == SCOPE_EXTENDED else {}
        if payload.get("task_id") != task_id:
            continue
        for path in payload.get("added_paths") or []:
            if isinstance(path, str) and path not in paths:
                paths.append(path)
    return paths


def effective_allowed_paths(allowed_paths: list[str], events: Iterable[dict[str, Any]], task_id: str) -> list[str]:
    """The plan's allowed_paths plus the task's scope extensions; empty (unrestricted) stays empty."""
    if not allowed_paths:
        return []
    return list(allowed_paths) + [p for p in added_paths(events, task_id) if p not in allowed_paths]


def extended_gate_timeout(events: Iterable[dict[str, Any]]) -> int | None:
    """The run's latest extended gate timeout, or None when no retry extended it."""
    timeout = None
    for event in events:
        if event.get("kind") == GATE_TIMEOUT_EXTENDED and type(value := _payload(event).get("timeout_sec")) is int:
            timeout = value
    return timeout


def effective_gate_timeout(events: Iterable[dict[str, Any]]) -> int:
    """The gate time limit the run is using now.

    The latest ``gate_timeout_extended`` or ``gate_started`` event names it (``gate_started`` records the
    project's configured limit); a run with neither uses the gate default.
    """
    timeout = DEFAULT_GATE_TIMEOUT_SEC
    for event in events:
        if event.get("kind") in (GATE_TIMEOUT_EXTENDED, "gate_started") and type(
            value := _payload(event).get("timeout_sec")
        ) is int:
            timeout = value
    return timeout


def _model_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair each ``role_invoked`` with the ``role_completed`` its call wrote."""
    pending: dict[tuple[Any, ...], str] = {}
    calls: list[dict[str, Any]] = []
    for event in events:
        kind = event.get("kind")
        payload = _payload(event)
        slot = (event.get("task_id"), event.get("milestone_id"), str(event.get("actor") or ""),
                str(payload.get("call_id") or ""))
        if kind == "role_invoked":
            # A resumed call supersedes an interrupted invocation in the same timeline slot.
            pending[slot] = str(payload.get("artifact_key") or "")
        elif kind == "role_completed":
            calls.append({
                **{k: payload[k] for k in ("purpose", "call_id") if k in payload},
                "event_id": int(event["id"]),
                "task_id": event.get("task_id"),
                "artifact_key": pending.pop(slot, ""),
                "role": payload.get("role"),
                "model": f"{payload.get('provider')}:{payload.get('model')}",
                "status": payload.get("status"),
                "exit_code": payload.get("exit_code"),
                "duration_sec": payload.get("duration_sec"),
                "cost_usd": payload.get("cost_usd"),
                "at": event["created_at"],
            })
    return calls


def _out_of_scope_tests(events: Iterable[dict[str, Any]], task_id: str) -> list[str]:
    """The failing test files the mechanical gate attributed to the task outside its allowed_paths."""
    found: list[str] = []
    for event in events:
        if event.get("task_id") != task_id or event.get("kind") != "mechanical_gate_caught":
            continue
        listed = _payload(event).get("out_of_scope_tests")
        for path in listed if isinstance(listed, list) else []:
            if isinstance(path, str) and path not in found:
                found.append(path)
    return found


def _receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    facts = {key: receipt[key] for key in (
        "event_id", "command", "exit_code", "duration_sec", "output_tail", "created_at",
    )}
    if "environment_error" in receipt:
        facts["environment_error"] = receipt["environment_error"]
    return facts


def _commit_failure_summary(
    repo_path: str | None,
    events: list[dict[str, Any]],
    task_id: str,
) -> dict[str, Any] | None:
    """Summarize the latest ``task_commit_failed`` event in the current failure epoch, if any."""
    commit_events = [
        event for event in events
        if event.get("task_id") == task_id and event.get("kind") == "task_commit_failed"
    ]
    if not commit_events:
        return None
    payload = _payload(commit_events[-1])
    raw_patch = payload.get("patch")
    patch = raw_patch if isinstance(raw_patch, str) else None
    raw_files = payload.get("files")
    files = [str(item) for item in raw_files] if isinstance(raw_files, list) else []
    diff_head = ""
    if patch and repo_path:
        try:
            repo_root = Path(repo_path).resolve()
            patch_rel = Path(patch)
            if not patch_rel.is_absolute():
                candidate = (repo_root / patch_rel).resolve()
                if candidate.is_relative_to(repo_root):
                    blob = _read_bounded(candidate)
                    if blob:
                        diff_head = str(blob["text"])[:_COMMIT_DIFF_HEAD_CHARS]
        except (OSError, RuntimeError, ValueError):
            diff_head = ""
    return {
        "patch": patch,
        "files": files,
        "diff_head": diff_head,
    }


def _latest_milestone_review(raw: str | None, *, current_epoch: bool) -> _MilestoneReview | None:
    try:
        review = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(review, dict):
        return None

    summary = review.get("summary")
    latest: _MilestoneReview = {
        "verdict": review.get("verdict"),
        "summary": summary[:1000] if isinstance(summary, str) else "",
        "blocking_issues": [],
        "fix_round": review.get("fix_round"),
        "current_epoch": current_epoch,
    }
    issues = review.get("blocking_issues")
    if isinstance(issues, list):
        for issue in issues:
            latest["blocking_issues"].append(issue)
            if len(json.dumps(latest, ensure_ascii=False)) > 4000:
                latest["blocking_issues"].pop()
                break
    return latest


def _milestone_failure_facts(milestone: Mapping[str, Any], current: Iterable[dict[str, Any]]) -> _MilestoneFailureFacts:
    milestone_id = milestone["id"]
    artifact_prefix = f"milestone_{milestone_id}_fix_r"
    artifact_key: str | None = None
    rejections: deque[_ReviewRejection] = deque(maxlen=3)
    fix_rounds: list[_MilestoneFixRound] = []
    for event in current:
        if event["milestone_id"] != milestone_id:
            continue
        kind = event["kind"]
        if kind == "milestone_rejected":
            rejections.append({"event_id": int(event["id"]), "actor": event["actor"], "message": event["message"][:2000]})
        elif kind == "role_invoked" and not event["task_id"]:
            # The reviewer is invoked after each repair, so keep the last repair key rather than the last key.
            payload = _payload(event)
            key = payload.get("artifact_key")
            purpose = payload.get("purpose")
            if isinstance(key, str) and (purpose == "milestone_repair" or not purpose and key.startswith(artifact_prefix)):
                artifact_key = key
        elif kind == "milestone_fix_round":
            fix_rounds.append({"round": _payload(event).get("round"), "outcome": "unknown", "actor": None, "message": None})
        elif kind in _FIX_OUTCOMES and fix_rounds and fix_rounds[-1]["outcome"] == "unknown":
            # Errors carry no round payload. Attribute the first matching result to the open round.
            current_round = fix_rounds[-1]
            if kind == "milestone_fix_round_voided" and _payload(event).get("round") != current_round["round"]:
                continue
            current_round.update(outcome=_FIX_OUTCOMES[kind], actor=event["actor"], message=event["message"][:500])
    return {
        "latest_review": _latest_milestone_review(milestone["review_json"], current_epoch=bool(rejections)),
        "last_fix_artifact_key": artifact_key,
        "review_rejections": list(rejections),
        "fix_rounds": fix_rounds,
    }


def failure_facts(store: StateStore, run_id: str) -> dict[str, Any]:
    """The run record behind a failure, for display as is and as model context.

    Event-based details cover each node's current cycle: events after its own latest explicit
    retry, so retrying a sibling does not hide the evidence of a task still failed.
    """
    return _failure_facts(store.failure_snapshot(run_id))


def _failure_facts(snapshot: FailureSnapshot) -> dict[str, Any]:
    run, events, tasks, milestones_in_run, reviews = snapshot
    run_id = run["id"]
    index = ReviewEvidence(Path(run["repo_path"]), run_id, events) if reviews is not None else None

    def add_review(entry: dict[str, Any], node: NodeKey, mid: str) -> None:
        if index is None or reviews is None:
            return
        state = reviews[node]
        entry["latest_review"] = None
        if not state or not state.reviews:
            return
        # The ledger already merges repeated checks and excludes suggestions and resolved IDs.
        projection = compatibility_projection(state)
        assert projection is not None
        last = state.reviews[-1].review.request
        entry["latest_review"] = {
            "verdict": projection["verdict"], "summary": projection["summary"][:1000],
            "blocking_issues": projection["blocking_issues"], "fix_round": state.repairs_used,
            "current_epoch": last.candidate.cycle == state.cycle == node_cycle(events, node),
            "evidence": [index.lookup(a, node, mid) for a in state.reviews],
        }

    failed_tasks = []
    for task in tasks:
        if task["status"] != TaskStatus.FAILED.value:
            continue
        task_id = task["id"]
        current = node_events(events, "task", task_id)
        receipts = gate_receipts(current)
        calls = _model_calls(current)
        try:
            spec = json.loads(task["spec_json"] or "{}")
        except ValueError:
            spec = {}
        exec_errors = [
            {"event_id": int(event["id"]), "message": str(event.get("message") or "")}
            for event in current if event.get("task_id") == task_id and event.get("kind") == "task_exec_error"
        ]
        task_entry: dict[str, Any] = {
            "task_id": task_id,
            "milestone_id": task["milestone_id"],
            "title": task["title"],
            "role": task["current_role"],
            "allowed_paths": effective_allowed_paths([str(p) for p in spec.get("allowed_paths") or []], events, task_id),
            "verify_cmd": spec.get("verify_cmd"),
            "attempts": int(task["attempts"] or 0),
            "executions": [call for call in calls if call["task_id"] == task_id],
            "gate_receipts": [
                _receipt(r) for r in receipts if r["scope"] == "task" and r["target_id"] == task_id
            ],
            "exec_errors": exec_errors,
            "last_error": task["last_error"] or "",
            "out_of_scope_tests": _out_of_scope_tests(current, task_id),
        }
        commit_failure = _commit_failure_summary(run.get("repo_path"), current, task_id)
        if commit_failure is not None:
            task_entry["commit_failure"] = commit_failure
        add_review(task_entry, NodeKey(run_id, "task", task_id), task["milestone_id"])
        failed_tasks.append(task_entry)

    milestones = []
    for milestone in milestones_in_run:
        milestone_id = milestone["id"]
        entry: dict[str, Any] = {
            "milestone_id": milestone_id,
            "status": milestone["status"],
            "branch_name": milestone["branch_name"],
            "gate_receipts": [],
        }
        if milestone["status"] == TaskStatus.FAILED.value:
            current = node_events(events, "milestone", milestone_id)
            receipts = gate_receipts(current)
            entry["gate_receipts"] = [
                _receipt(r) for r in receipts if r["scope"] == "milestone" and r["target_id"] == milestone_id
            ]
            entry.update(_milestone_failure_facts(milestone, current))
            add_review(entry, NodeKey(run_id, "milestone", milestone_id), milestone_id)
        milestones.append(entry)

    limit_state = compute_run_limit_state(events)
    return {
        "run": {
            "run_id": run_id,
            "status": run["status"],
            "mode": run["mode"],
            "summary": run["summary"] or "",
            "created_at": run["created_at"],
            "finished_at": run["finished_at"],
            "has_guided_session": bool(run.get("launch_request_id")),
        },
        "milestones": milestones,
        "tasks": [{
            "task_id": t["id"], "milestone_id": t["milestone_id"], "status": t["status"],
            "attempts": int(t["attempts"] or 0),
        } for t in tasks],
        "failed_tasks": failed_tasks,
        "limit_state": {key: limit_state[key] for key in ("limits", "usage", "reached")},
        "gate_timeout_sec": effective_gate_timeout(events),
        "failure_epoch": failure_epoch(events),
    }


def failure_signals(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministic hints the model's category must agree with."""
    timed_out: list[str] = []
    out_of_scope: list[str] = []
    milestone_review_rejected: list[str] = []
    remediation_stalled: list[str] = []
    repeated = False
    for task in facts["failed_tasks"]:
        receipts = task["gate_receipts"]
        if receipts and receipts[-1]["exit_code"] == 124:
            timed_out.append(task["task_id"])
        out_of_scope.extend(path for path in task["out_of_scope_tests"] if path not in out_of_scope)
        same = [
            r["exit_code"] for r in receipts
            if r["command"] == task["verify_cmd"] and r.get("environment_error") is None
        ]
        if len(same) >= 2 and same[-1] == same[-2] and same[-1] not in (0, 124):
            repeated = True
    for milestone in facts["milestones"]:
        milestone_id = milestone["milestone_id"]
        receipts = milestone["gate_receipts"]
        if receipts and receipts[-1]["exit_code"] == 124:
            timed_out.append(milestone_id)
        if milestone.get("status") != TaskStatus.FAILED.value:
            continue
        if milestone.get("review_rejections"):
            milestone_review_rejected.append(milestone_id)
        rounds = milestone.get("fix_rounds")
        if rounds and rounds[-1]["outcome"] == "error" and _STALLED_REMEDIATION.match(rounds[-1]["message"] or ""):
            remediation_stalled.append(milestone_id)
    return {
        "timed_out": bool(timed_out),
        "timed_out_targets": timed_out,
        "exec_error": any(task["exec_errors"] for task in facts["failed_tasks"]),
        "out_of_scope_tests": sorted(out_of_scope),
        "repeated_gate_failure": repeated,
        "milestone_review_rejected": milestone_review_rejected,
        "remediation_stalled": remediation_stalled,
    }


def _execution_call(call: Mapping[str, Any]) -> bool:
    if call.get("purpose"):
        return call["purpose"] in ("task_execute", "task_repair")
    return "_exec_" in call["artifact_key"]


def failed_models(facts: Mapping[str, Any]) -> set[str]:
    return {
        call["model"] for task in facts["failed_tasks"] for call in task["executions"]
        if _execution_call(call)
    }


# ----------------------------------------------------------------------
# Target model
# ----------------------------------------------------------------------


def _base_spec(spec: str) -> str:
    return spec.split("@", 1)[0]


def read_only_capable(provider: ProviderConfig) -> bool:
    """HTTP calls never touch the checkout; a CLI needs known read-only flags."""
    if provider.type == "http":
        return True
    return provider.type == "cli" and bool(provider.command) and bool(read_only_cli_flags(provider))


def _selected_l0_model(repo: Path) -> str | None:
    try:
        selected = load_session(repo)["brainstorm"].get("selected_l0_model")
    except (OSError, ValueError):
        return None
    return selected if isinstance(selected, str) and selected.strip() else None


def run_subscription_only(events: Iterable[Mapping[str, Any]], cfg: BatonConfig) -> bool:
    """Resolve the effective subscription_only lock for a run from its latest launch selection."""
    for event in reversed(list(events)):
        if event.get("kind") == "guided_launch_selection":
            override = _payload(event).get("subscription_only")
            return bool(override) if override is not None else cfg.policies.subscription_only
    return cfg.policies.subscription_only


def pick_diagnosis_target(
    cfg: BatonConfig,
    repo: Path,
    failed_model: str | Iterable[str] | None,
    requested: str | None = None,
    *,
    provider_ready: Callable[[str], bool] | None = None,
    credentials_path: Path | None = None,
    run_specs: Iterable[str] = (),
    subscription_only: bool | None = None,
) -> dict[str, Any] | None:
    """Choose a read-only model that differs from the failed executor.

    An explicit ``requested`` spec is validated like the brainstorm model picker and raises
    ``DiagnosisError``. Otherwise the Guided L0 selection comes first, then the roles in
    brainstorm order with their fallbacks, then ``run_specs``, the team the failed run was launched
    with: a new project may run a team its config does not name. When only the failed model is left it is used with
    ``heterogeneous: False``; ``None`` means no read-only target is available.
    """
    from .dispatch_policy import is_confirmed_subscription_provider

    effective_subscription_only = cfg.policies.subscription_only if subscription_only is None else bool(subscription_only)
    models = [failed_model] if isinstance(failed_model, str) else list(failed_model or ())
    failed = {_base_spec(model) for model in models}

    def target(provider: str, model: str) -> dict[str, Any]:
        spec = f"{provider}:{model}"
        return {"provider": provider, "model": model, "spec": spec, "heterogeneous": _base_spec(spec) not in failed}

    if requested is not None:
        provider_name, separator, model = requested.strip().partition(":") if isinstance(requested, str) else ("", "", "")
        if not separator or provider_name not in cfg.providers or not model.strip():
            raise DiagnosisError("invalid_model", "model must name a configured provider and model")
        provider = cfg.providers[provider_name]
        if not read_only_capable(provider):
            raise DiagnosisError("not_read_only", f"{provider_name} has no read-only mode for a diagnosis")
        if effective_subscription_only and not is_confirmed_subscription_provider(provider_name, provider):
            raise DiagnosisError(
                "subscription_only",
                f"{provider_name} is billed by use and blocked by subscription_only policy",
            )
        return target(provider_name, model.strip())

    if provider_ready is None:
        from .credentials import probe_role_or_provider

        def provider_ready(name: str) -> bool:
            return bool(probe_role_or_provider(cfg, provider=name, credentials_path=credentials_path)["ok"])

    readiness: dict[str, bool] = {}

    def is_ready(name: str) -> bool:
        if name not in readiness:
            readiness[name] = provider_ready(name)
        return readiness[name]

    configured = cfg.diagnosis.model
    if isinstance(configured, str) and configured.strip():
        provider_name, separator, model = configured.strip().partition(":")
        provider = cfg.providers.get(provider_name) if separator else None
        if (
            provider is not None
            and model.strip()
            and read_only_capable(provider)
            and (not effective_subscription_only or is_confirmed_subscription_provider(provider_name, provider))
            and is_ready(provider_name)
        ):
            return target(provider_name, model.strip())

    candidates: list[tuple[str, str]] = []
    selected = _selected_l0_model(repo)
    if selected and ":" in selected:
        candidates.append(tuple(selected.split(":", 1)))  # type: ignore[arg-type]
    for role_name in dict.fromkeys((*_ROLE_ORDER, *cfg.roles)):
        role = cfg.roles.get(role_name)
        if role is not None:
            candidates.append((role.provider, role.model))
            candidates.extend((fallback.provider, fallback.model) for fallback in role.fallback)
    candidates.extend(tuple(spec.split(":", 1)) for spec in run_specs if ":" in spec)  # type: ignore[misc]

    same_model: dict[str, Any] | None = None
    for provider_name, model in dict.fromkeys(candidates):
        provider = cfg.providers.get(provider_name)
        if provider is None or not model.strip() or not read_only_capable(provider):
            continue
        if effective_subscription_only and not is_confirmed_subscription_provider(provider_name, provider):
            continue
        if not is_ready(provider_name):
            continue
        found = target(provider_name, model)
        if found["heterogeneous"]:
            return found
        same_model = same_model or found
    return same_model


# ----------------------------------------------------------------------
# Validators shared with the retry transaction (wired into /retry by M2)
# ----------------------------------------------------------------------


def validate_scope_extension(
    add_paths: object,
    *,
    allowed_paths: list[str],
    tracked_paths: Iterable[str],
    out_of_scope_tests: Iterable[str],
) -> list[str]:
    """Return the concrete repo-relative files to add to a task's allowed_paths.

    Each path must be a tracked file on the failed milestone branch or a failing test the
    gate attributed to this task; globs, directories and Baton or Git internals are refused.
    """
    if not allowed_paths:
        raise DiagnosisError("unrestricted_task", "The task has no allowed_paths to extend.")
    if not isinstance(add_paths, list) or not 1 <= len(add_paths) <= MAX_ADD_PATHS:
        raise DiagnosisError("invalid_add_paths", f"add_paths must list 1 to {MAX_ADD_PATHS} paths.")
    tracked = set(tracked_paths)
    failing = set(out_of_scope_tests)
    result: list[str] = []
    for path in add_paths:
        if (
            not isinstance(path, str) or not path or path != path.strip() or "\\" in path
            or path.startswith("/") or re.match(r"[A-Za-z]:", path)
            or any(char in _GLOB_CHARS or ord(char) < 32 for char in path)
            or any(part in ("", ".", "..") for part in path.split("/"))
        ):
            raise DiagnosisError("invalid_path", f"{path!r} is not a repository-relative file path.")
        if path.split("/", 1)[0].casefold() in (".baton", ".git"):
            raise DiagnosisError("protected_path", f"{path!r} is inside .baton/ or .git/.")
        if _matches_any_glob(path, allowed_paths):
            raise DiagnosisError("already_allowed", f"{path!r} is already covered by allowed_paths.")
        if path not in tracked and path not in failing:
            raise DiagnosisError("unknown_path", f"{path!r} is neither a tracked file nor a failing out-of-scope test.")
        if path not in result:
            result.append(path)
    return result


def validate_gate_timeout(
    timeout_sec: object, *, latest_exit_code: int | None, current_timeout_sec: int = DEFAULT_GATE_TIMEOUT_SEC,
) -> int:
    """Accept a longer gate timeout only after the task's latest gate timed out (exit 124)."""
    if latest_exit_code != 124:
        raise DiagnosisError("not_timed_out", "The task's latest gate receipt did not time out.")
    if type(timeout_sec) is not int or not current_timeout_sec < timeout_sec <= MAX_GATE_TIMEOUT_SEC:
        raise DiagnosisError(
            "invalid_gate_timeout",
            f"gate_timeout_sec must be a whole number above {current_timeout_sec} and at most {MAX_GATE_TIMEOUT_SEC}.",
        )
    return timeout_sec


def validate_recommended_action(
    raw: object, *, facts: Mapping[str, Any], tracked_paths: Iterable[str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Dry-run a proposed action. Returns ``(action, None)`` or ``(None, reason)``; ``kind: none`` is ``(None, None)``."""
    if raw is None:
        return None, None
    if not isinstance(raw, Mapping) or raw.get("kind") not in ACTION_KINDS:
        return None, "invalid_action"
    kind = raw["kind"]
    if kind == "none":
        return None, None
    note = raw.get("note")
    if note is None:
        note = ""
    if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
        return None, "invalid_note"
    failed = {task["task_id"]: task for task in facts["failed_tasks"]}
    task_id = raw.get("task_id")
    action: dict[str, Any] = {"kind": kind, "task_id": None, "add_paths": [], "gate_timeout_sec": None, "note": note}
    if task_id is not None or kind in ("retry_with_scope", "retry_with_gate_timeout"):
        if not isinstance(task_id, str) or task_id not in failed:
            return None, "unknown_task"
        action["task_id"] = task_id
    try:
        if kind == "retry_with_scope":
            task = failed[task_id]
            action["add_paths"] = validate_scope_extension(
                raw.get("add_paths"), allowed_paths=task["allowed_paths"], tracked_paths=tracked_paths,
                out_of_scope_tests=task["out_of_scope_tests"],
            )
        elif kind == "retry_with_gate_timeout":
            receipts = failed[task_id]["gate_receipts"]
            action["gate_timeout_sec"] = validate_gate_timeout(
                raw.get("gate_timeout_sec"), latest_exit_code=receipts[-1]["exit_code"] if receipts else None,
                current_timeout_sec=facts.get("gate_timeout_sec", DEFAULT_GATE_TIMEOUT_SEC),
            )
    except DiagnosisError as exc:
        return None, exc.code
    return action, None


# ----------------------------------------------------------------------
# Retry actions: validation inside the retry transaction, and what the engine reads back
# ----------------------------------------------------------------------


def find_retry_replay(events: Iterable[dict[str, Any]], idempotency_key: str) -> dict[str, Any] | None:
    """The ``failure_retried`` payload an earlier retry with this key recorded, if any."""
    found = None
    for event in events:
        if event.get("kind") == "failure_retried" and _payload(event).get("idempotency_key") == idempotency_key:
            found = _payload(event)
    return found


def check_handoff_replay(
    replay: Mapping[str, Any], rerun: bool | None, *, receipt: Mapping[str, str] | None = None,
) -> None:
    """Do not allow a handoff replay to change the verification or reimplementation group."""
    if replay.get("repair_contract") == 1 and (
            (replay.get("applied") or {}).get("rerun_failed_tasks") is not rerun
            or receipt and any(replay.get(k) != v for k, v in receipt.items())):
        raise DiagnosisError("idempotency_key_conflict", "This key belongs to a different handoff.")


def check_retry_replay(replay: Mapping[str, Any], retry_task_ids: object, retry_model: object) -> None:
    """V1 binds the selected tasks and model, including the default batch target."""
    if replay.get("repair_contract") != 1 and replay.get("retry_task_ids") is None and retry_task_ids is None:
        return

    def targets(value: object) -> object:
        if value is None:
            return None
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return sorted(value)
        return repr(value)

    requested_model = None if retry_model is None else _model_spec(retry_model) or repr(retry_model)
    if (targets(replay.get("retry_task_ids")) != targets(retry_task_ids)
            or replay.get("retry_model") != requested_model):
        raise DiagnosisError(
            "idempotency_key_conflict", "idempotency_key was already used for other retry targets or another model.",
        )


def select_retry_tasks(
    selection: object, tasks: list[Mapping[str, Any]], milestones: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate ``retry_task_ids`` as a whole: FAILED tasks of one failed milestone, each ready to run.

    Returns the sorted selection, its milestone and the failed tasks it leaves for a later retry.
    """
    if (not isinstance(selection, list) or not selection
            or any(not isinstance(item, str) or not item.strip() for item in selection)):
        raise DiagnosisError("invalid_retry_task_ids", "retry_task_ids must be a non-empty list of task IDs.")
    if len(set(selection)) != len(selection):
        raise DiagnosisError("invalid_retry_task_ids", "retry_task_ids lists a task more than once.")
    rows = {task["id"]: task for task in tasks}
    failed = sorted(task_id for task_id, task in rows.items() if task["status"] == TaskStatus.FAILED.value)
    if not failed:
        raise DiagnosisError(
            "retry_task_ids_unsupported", "This failure has no failed tasks to select. Retry without retry_task_ids.",
        )
    for task_id in selection:
        if task_id not in rows:
            raise DiagnosisError("unknown_task", f"{task_id!r} is not a task of this run.")
        if task_id not in failed:
            raise DiagnosisError("task_not_failed", f"{task_id!r} is {rows[task_id]['status']}, not FAILED.")
    milestone_ids = {rows[task_id]["milestone_id"] for task_id in selection}
    if len(milestone_ids) != 1:
        raise DiagnosisError("cross_milestone_retry", "retry_task_ids must belong to one milestone.")
    milestone_id = milestone_ids.pop()
    if not any(m["id"] == milestone_id and m["status"] == TaskStatus.FAILED.value for m in milestones):
        raise DiagnosisError("milestone_not_failed", f"Milestone {milestone_id} is not FAILED.")
    siblings = {task_id: task for task_id, task in rows.items() if task["milestone_id"] == milestone_id}
    for task_id in selection:
        try:
            depends_on = json.loads(rows[task_id]["spec_json"] or "{}").get("depends_on") or []
        except (ValueError, AttributeError):
            depends_on = []
        unmet = [dep for dep in depends_on if dep in siblings and siblings[dep]["status"] != TaskStatus.PASSED.value]
        if unmet:
            raise DiagnosisError(
                "dependencies_unmet", f"{task_id} depends on {', '.join(unmet)}, which has not passed.",
            )
    chosen = sorted(selection)
    return {"task_ids": chosen, "milestone_id": milestone_id,
            "remaining_task_ids": [task_id for task_id in failed if task_id not in chosen]}


def _latest_task_exit_code(events: list[dict[str, Any]], task_id: str) -> int | None:
    codes = [r["exit_code"] for r in gate_receipts(events) if r["scope"] == "task" and r["target_id"] == task_id]
    return codes[-1] if codes else None


def _model_spec(raw: object) -> str | None:
    """The trimmed ``provider:model[@effort]`` string, or None when ``raw`` is not one."""
    spec = raw.strip() if isinstance(raw, str) else ""
    provider, _, model_spec = spec.partition(":")
    model, effort_separator, effort = model_spec.partition("@")
    if (
        not provider or not model or (effort_separator and not effort)
        or len(spec) > 256 or any(char.isspace() for char in spec)
    ):
        return None
    return spec


def validate_retry_model(
    retry_model: object, cfg: BatonConfig | None = None, *, needs_worktree_edits: bool = True,
) -> str:
    """Validate a one-time model override for the stage being retried."""
    spec = _model_spec(retry_model)
    if spec is None:
        raise DiagnosisError("invalid_retry_model", "retry_model must be a valid provider:model[@effort] string.")
    provider = spec.partition(":")[0]
    if cfg is not None:
        if provider not in cfg.providers:
            raise DiagnosisError("unknown_retry_provider", f"Provider {provider!r} is not configured.")
        if needs_worktree_edits and cfg.providers[provider].type == "http":
            raise DiagnosisError(
                "http_provider_cannot_edit", f"Provider {provider!r} is HTTP-only and cannot edit files in a worktree.",
            )
    return spec


def validate_node_model(model: object, cfg: BatonConfig, *, needs_worktree_edits: bool) -> str:
    """Check the form and provider of a model chosen for one task or milestone; it is stored as sent."""
    spec = _model_spec(model)
    if spec is None or spec != model:
        raise DiagnosisError(
            "invalid_model", "Write the model as provider:model[@effort[+speed]], without spaces, in 256 characters or fewer.",
        )
    provider = spec.partition(":")[0]
    if provider not in cfg.providers:
        raise DiagnosisError("unknown_provider", f"No provider named {provider!r} is configured.")
    if needs_worktree_edits and cfg.providers[provider].type == "http":
        raise DiagnosisError(
            "http_provider_cannot_edit", f"{provider!r} answers over HTTP only; executing or fixing needs a worktree.",
        )
    return spec


def validate_offered_model(spec: str, options: Iterable[Mapping[str, Any]], provider: ProviderConfig) -> None:
    """Accept a listed model and effort, and only a speed the provider's command template can carry.

    The engine does not recover from a spec its command template rejects: the run would fail when the node starts.
    """
    base, speed = split_speed(spec)
    provider_name, _, model_spec = base.partition(":")
    model, _, effort = model_spec.partition("@")
    option = next((item for item in options if (item["provider"], item["model"]) == (provider_name, model)), None)
    if option is None:
        raise DiagnosisError("invalid_model", f"{provider_name}:{model} is not among the models offered for this node.")
    if effort and effort not in option["efforts"]:
        raise DiagnosisError("invalid_model", f"{provider_name}:{model} does not offer the effort {effort!r}.")
    try:
        if with_speed(base, speed) != spec:
            raise ValueError("A '+' must be followed by a speed.")
        format_command_template(
            provider.command, model=spec.partition(":")[2], workdir=Path(), prompt_file=Path(), output_file=Path(),
        )
    except ValueError as exc:
        raise DiagnosisError("invalid_model", f"{spec} cannot run on {provider_name!r}: {exc}") from exc


def plan_retry(
    repo: Path,
    events: list[dict[str, Any]],
    tasks: list[Mapping[str, Any]],
    milestones: list[Mapping[str, Any]],
    *,
    note: object = None,
    note_source: object = None,
    diagnosis_id: object = None,
    scope_extension: object = None,
    gate_timeout_sec: object = None,
    idempotency_key: object = None,
    retry_model: object = None,
    retry_task_ids: object = None,
    contract: Contract = Contract.LEGACY,
    cfg: BatonConfig | None = None,
) -> dict[str, Any]:
    """Validate the optional parts of a retry of a FAILED run against its record.

    Raises ``DiagnosisError``: ``diagnosis_stale`` when the diagnosis belongs to an earlier
    failure, any other code for a bad request. Reads only the given rows, plus the failed
    milestone's tracked files from Git when a scope extension names one. ``retry_task_ids``
    needs ``repair_contract=1``. A selection that leaves failed tasks behind cannot carry an
    option that acts on the whole run.
    """
    if idempotency_key is not None:
        try:
            validate_idempotency_key(idempotency_key)
        except ValueError as exc:
            raise DiagnosisError("invalid_idempotency_key", str(exc)) from exc
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE_CHARS):
        raise DiagnosisError("invalid_note", f"note must be text of at most {MAX_NOTE_CHARS} characters.")
    note = (note.strip() or None) if isinstance(note, str) else None
    if note_source is not None and note_source not in NOTE_SOURCES:
        raise DiagnosisError("invalid_note_source", "note_source must be human or diagnosis.")
    if note_source == "diagnosis" and diagnosis_id is None:
        raise DiagnosisError("invalid_note_source", "A note from a diagnosis needs its diagnosis_id.")

    epoch = failure_epoch(events)
    if diagnosis_id is not None:
        started = next((
            _payload(e) for e in events
            if e.get("kind") == STARTED and _payload(e).get("diagnosis_id") == diagnosis_id
        ), None) if isinstance(diagnosis_id, str) else None
        if started is None:
            raise DiagnosisError("unknown_diagnosis", f"The run has no diagnosis {diagnosis_id!r}.")
        if started.get("failure_epoch") != epoch:
            raise DiagnosisError("diagnosis_stale", f"Diagnosis {diagnosis_id} belongs to an earlier failure.")

    selection = None
    if retry_task_ids is not None:
        if contract != Contract.V1:
            raise DiagnosisError(
                "retry_task_ids_unsupported", "This run predates targeted retries. Retry without retry_task_ids.",
            )
        selection = select_retry_tasks(retry_task_ids, list(tasks), list(milestones))
        if selection["remaining_task_ids"] and gate_timeout_sec is not None:
            raise DiagnosisError(
                "partial_retry_global_option",
                "A longer gate timeout applies to the whole run. Select every failed task or retry without it.",
            )
    failed = {task["id"]: task for task in tasks if task["status"] == TaskStatus.FAILED.value}
    scope = None
    if scope_extension is not None:
        if not isinstance(scope_extension, Mapping) or set(scope_extension) != {"task_id", "add_paths"}:
            raise DiagnosisError("invalid_scope_extension", "scope_extension needs exactly task_id and add_paths.")
        task_id = scope_extension["task_id"]
        if not isinstance(task_id, str) or task_id not in failed:
            raise DiagnosisError("unknown_task", f"{task_id!r} is not a FAILED task of this run.")
        if selection is not None and task_id not in selection["task_ids"]:
            raise DiagnosisError("scope_extension_outside_selection", f"{task_id} is not among retry_task_ids.")
        try:
            spec = json.loads(failed[task_id]["spec_json"] or "{}")
        except ValueError:
            spec = {}
        previous = effective_allowed_paths([str(p) for p in spec.get("allowed_paths") or []], events, task_id)
        branch = next((m["branch_name"] for m in milestones if m["id"] == failed[task_id]["milestone_id"]), None)
        added = validate_scope_extension(
            scope_extension["add_paths"], allowed_paths=previous,
            tracked_paths=_tracked_paths(repo, f"refs/heads/{branch}") if branch else (),
            out_of_scope_tests=_out_of_scope_tests(node_events(events, "task", task_id), task_id),
        )
        scope = {"task_id": task_id, "added_paths": added, "previous_allowed_paths": previous,
                 "effective_allowed_paths": previous + added}
    gate = None
    if gate_timeout_sec is not None:
        timed_out = [task_id for task_id in failed
                     if _latest_task_exit_code(node_events(events, "task", task_id), task_id) == 124]
        previous_timeout = effective_gate_timeout(events)
        timeout = validate_gate_timeout(
            gate_timeout_sec, latest_exit_code=124 if timed_out else None, current_timeout_sec=previous_timeout,
        )
        gate = {"timeout_sec": timeout, "previous_timeout_sec": previous_timeout, "task_ids": timed_out}
    selected_model = None
    if retry_model is not None:
        needs_worktree_edits = bool(failed) or any(m["status"] == TaskStatus.FAILED.value for m in milestones)
        selected_model = validate_retry_model(retry_model, cfg, needs_worktree_edits=needs_worktree_edits)
    return {
        "note": note, "note_source": (note_source or "human") if note else None,
        "diagnosis_id": diagnosis_id, "idempotency_key": idempotency_key, "failure_epoch": epoch,
        "scope": scope, "gate": gate, "retry_model": selected_model,
        **({"selection": selection} if selection is not None else {}),
    }


@dataclass(frozen=True)
class TaskOverlay:
    """What retries layered over a task's plan entry, which itself never changes."""

    allowed_paths: list[str]
    retry_note: str  # the whole "## Retry Note" section, or ""
    retry_model: str | None = None


def _latest_retry(events: list[dict[str, Any]]) -> dict[str, Any]:
    return next((_payload(e) for e in reversed(events) if e.get("kind") == "failure_retried"), {})


def _requested_retry(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The latest retry someone asked for. An approval only starts a new cycle for one node within it."""
    retries = (_payload(e) for e in reversed(events) if e.get("kind") == "failure_retried")
    return next((retry for retry in retries if "decision_id" not in retry), {})


def _retry_model(retry: Mapping[str, Any]) -> str | None:
    model = retry.get("retry_model")
    return model if isinstance(model, str) and model else None


def _note_attribution(retry: Mapping[str, Any], events: list[dict[str, Any]]) -> str:
    if retry.get("source") != "auto_apply" and retry.get("note_source") != "diagnosis":
        return "The project owner added this note when retrying after a failure."
    model = next((
        _payload(e).get("target") for e in events
        if e.get("kind") == STARTED and _payload(e).get("diagnosis_id") == retry.get("diagnosis_id")
    ), None) or "a model"
    if retry.get("source") == "auto_apply":
        return f"A failure diagnosis by {model}, forwarded by the engine under the project setting `{AUTO_APPLY_SETTING}`."
    return f"A failure diagnosis by {model}, forwarded by the project owner when retrying."


def task_overlay(events: list[dict[str, Any]], task_id: str, allowed_paths: list[str]) -> TaskOverlay:
    """Return the task's effective scope and the settings of the latest retry that selected this task."""
    effective = effective_allowed_paths(allowed_paths, events, task_id)
    retry = _overlay_retry(events, "task", task_id)
    model = None
    lines: list[str] = []
    if retry:
        if retry.get("mode") != "handoff":
            model = _retry_model(retry)
        note = retry.get("note")
        if isinstance(note, str) and note.strip():
            lines += [_note_attribution(retry, events), "", note.strip()]
        added = effective[len(allowed_paths):]
        if added and not ((retry.get("source") == "auto_apply" or retry.get("note_source") == "diagnosis")
                          and any(e["kind"] == SNAPSHOT_EVENT for e in events)):
            listed = ", ".join(f"`{path}`" for path in added)
            lines += ([""] if lines else []) + [f"A retry added {listed} to this task's allowed_paths. {SCOPE_RULE}"]
    return TaskOverlay(effective, "## Retry Note\n" + "\n".join(lines) if lines else "", model)


def milestone_retry_note(events: list[dict[str, Any]], milestone_id: str) -> str:
    """Return the full note section when the milestone's own latest retry had no failed tasks."""
    retry = _overlay_retry(events, "milestone", milestone_id)
    if retry.get("task_ids") != [] or milestone_id not in (retry.get("milestone_ids") or []):
        return ""
    note = retry.get("note")
    if not isinstance(note, str) or not note.strip():
        return ""
    return f"## Retry Note\n{_note_attribution(retry, events)}\n\n{note.strip()}\n\n"


def milestone_retry_model(events: list[dict[str, Any]], milestone_id: str) -> str | None:
    """Return the override of the milestone's own latest retry when it had no failed tasks.

    A task retry that only reopens the milestone for scheduling neither sets nor clears it.
    """
    retry = _overlay_retry(events, "milestone", milestone_id)
    if (
        retry.get("mode") == "handoff"
        or retry.get("task_ids") != []
        or milestone_id not in (retry.get("milestone_ids") or [])
    ):
        return None
    return _retry_model(retry)


def planner_retry_model(events: list[dict[str, Any]]) -> str | None:
    """Return the latest override for a retry that has no failed tasks or milestones."""
    retry = _latest_retry(events)
    if retry.get("task_ids") == [] and retry.get("milestone_ids") == []:
        return _retry_model(retry)
    return None


# The two model keys each node kind carries in its node_model_updated payload, in payload order.
NODE_MODEL_FIELDS = {"task": ("execute_model", "review_model"), "milestone": ("review_model", "fix_model")}


@dataclass(frozen=True)
class NodeModels:
    """The models a person chose for one task or milestone; None keeps the default."""

    execute_model: str | None = None  # task
    review_model: str | None = None  # task and milestone
    fix_model: str | None = None  # milestone


def node_model_choices(events: Iterable[dict[str, Any]]) -> Iterable[tuple[tuple[str, str], dict[str, str | None]]]:
    """Yield complete choices in event order. Missing fields clear earlier values."""
    for event in events:
        if event.get("kind") != "node_model_updated":
            continue
        payload = _payload(event)
        kind, target = payload.get("node_kind"), payload.get("target_id")
        if not isinstance(kind, str) or kind not in NODE_MODEL_FIELDS or not isinstance(target, str):
            continue
        models = {key: payload.get(key) for key in NODE_MODEL_FIELDS[kind]}
        if all(value is None or isinstance(value, str) for value in models.values()):
            yield (kind, target), models


def node_models(events: Iterable[dict[str, Any]], node_kind: str, target_id: str) -> NodeModels:
    matches = (models for key, models in node_model_choices(events) if key == (node_kind, target_id))
    latest = deque(matches, maxlen=1)
    return NodeModels(**latest[0]) if latest else NodeModels()


def _repair_hold(store: StateStore, run_id: str, events: list[dict[str, Any]]) -> str | None:
    """Why an automatic retry may not open a new cycle for a failed repair_contract=1 node.

    A new cycle would reset the node's rejection and repair counters, so open review duty,
    an exhausted repair budget or a recorded repair stop (lock, quota, budget) leaves it to a person.
    An open human decision already holds the run: ``retry_failed_run`` refuses every retry while one
    is open, so that refusal (recorded as ``retry_rejected``) is the stop reported for it.
    """
    if store.repair_contract(run_id) != Contract.V1 or store.list_open_decisions(run_id):
        return None
    nodes = [NodeKey(run_id, "task", t["id"]) for t in store.get_tasks(run_id)
             if t["status"] == TaskStatus.FAILED.value]
    nodes += [NodeKey(run_id, "milestone", m["id"]) for m in store.get_milestones(run_id)
              if m["status"] == TaskStatus.FAILED.value]
    for node in nodes:
        if hold := node_repair_hold(store.get_repair_state(node), node, events):
            return hold
    return None


def node_repair_hold(state: NodeState | None, node: NodeKey, events: list[dict[str, Any]]) -> str | None:
    if state is not None and (state.unresolved or state.pending):
        return "open_review"
    if state is not None and state.repair_limit is not None and state.repairs_used >= state.repair_limit:
        return "repair_budget_exhausted"
    task_id = node.target_id if node.node_kind == "task" else None
    if any(event["kind"] == "repair_stopped" and event.get("task_id") == task_id
           and (task_id or event.get("milestone_id") == node.target_id)
           for event in node_events(events, node.node_kind, node.target_id)):
        return "repair_stopped"
    return None


def parked_failures(events: list[dict[str, Any]], failed: set[str]) -> bool:
    """A targeted retry never delegates its unselected tasks to automatic diagnosis."""
    retry = _requested_retry(events)
    return "retry_task_ids" in retry and bool(failed - set(retry.get("task_ids") or ()))


def auto_apply_plan(
    store: StateStore, run_id: str, result: Mapping[str, Any] | None, *, chained: bool = False,
    policy: ApprovalPolicy | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Whether the engine may apply a diagnosis's proposal on its own.

    Returns ``(retry_failed_run keyword arguments, None)`` or ``(None, reason)``. ``chained`` means
    this failure came from a retry the engine itself applied in this process. ``policy`` is the run's
    approval policy: when it asks a person to approve task scope changes, widening a task's
    allowed paths is never automatic.
    """
    events = store.get_events(run_id, limit=-1)
    failed_ids = {task["id"] for task in store.get_tasks(run_id) if task["status"] == TaskStatus.FAILED.value}
    unattended = any(e["kind"] == SNAPSHOT_EVENT for e in events)
    retry = _latest_retry(events)
    if not unattended and retry.get("source") == "auto_apply":
        task_ids = retry.get("task_ids")
        if failed_ids & set(task_ids or []):
            return None, "repeat_after_auto_apply"
        milestone_ids = retry.get("milestone_ids") or []
        if task_ids == [] and milestone_ids and any(
            milestone["status"] == TaskStatus.FAILED.value and milestone["id"] in milestone_ids
            for milestone in store.get_milestones(run_id)
        ):
            return None, "repeat_after_auto_apply"
    if chained and not unattended:
        return None, "auto_apply_chain_limit"
    if _limit_reached(events):
        return None, "limit_reached"
    hold = store.auto_retry_hold(run_id, events) if unattended else _repair_hold(store, run_id, events)
    if hold is not None:
        return None, hold
    if result is None:
        return None, "no_diagnosis"
    if parked_failures(events, failed_ids):
        return None, "parked_failures"
    epoch = int(result["failure_epoch"])
    if result.get("superseded") or is_superseded(store, run_id, epoch):
        return None, "superseded"
    return auto_proposal(run_id, result, events, failed_ids, policy, unattended)


def auto_proposal(
    run_id: str, result: Mapping[str, Any], events: list[dict[str, Any]], failed_ids: set[str],
    policy: ApprovalPolicy | None, unattended: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    category, action = result.get("category"), result.get("recommended_action")
    if category == "undetermined":
        return None, "undetermined"
    if not action:
        return None, "no_action"
    kind = action["kind"]
    if kind not in AUTO_APPLICABLE:
        return None, "requires_confirmation"
    if (kind == "retry" and category != "transient") or (kind == "retry_with_scope" and category != "deterministic"):
        return None, "category_mismatch"
    task_id = action.get("task_id")
    current = node_events(events, "task", task_id) if task_id in failed_ids else []
    note = retry_diagnosis_note(result) if unattended else action.get("note") or None
    plan: dict[str, Any] = {
        "note": note, "note_source": "diagnosis" if note else None,
        "diagnosis_id": result["diagnosis_id"], "idempotency_key": f"auto:{run_id}:{int(result['failure_epoch'])}",
    }
    if kind == "retry_with_scope":
        if policy is not None and "task_scope_amendment" in policy.gates:
            return None, "approval_policy_requires_confirmation"
        # Only paths the gate itself attributed to the task, never the model's word alone.
        attributed = _out_of_scope_tests(current, task_id)
        if task_id not in failed_ids or any(path not in attributed for path in action["add_paths"]):
            return None, "path_not_in_out_of_scope_tests"
        plan["scope_extension"] = {"task_id": task_id, "add_paths": list(action["add_paths"])}
    elif kind == "retry_with_gate_timeout":
        if _latest_task_exit_code(current, task_id) != 124:
            return None, "not_timed_out"
        if unattended and extended_gate_timeout(events) is not None:
            return None, "gate_timeout_already_extended"
        plan["gate_timeout_sec"] = action["gate_timeout_sec"]
    return plan, None


def completed_retry_diagnosis(events: list[dict[str, Any]], diagnosis_id: str | None) -> dict[str, Any]:
    results = (_payload(e) for e in events if e["kind"] == COMPLETED)
    completed = [result for result in results if result.get("diagnosis_id") == diagnosis_id]
    if (not diagnosis_id or len(completed) != 1 or completed[0].get("superseded")
            or completed[0].get("failure_epoch") != failure_epoch(events)):
        raise DiagnosisError("diagnosis_stale", "Expected one completed diagnosis of this failure.")
    return completed[0]


def retry_diagnosis_note(result: Mapping[str, Any]) -> str:
    lines = [f"Root cause: {result.get('root_cause', '')}", "Evidence:"]
    lines.extend(f"- {item}" for item in result.get("evidence", ()))
    body = "\n".join(lines)[:MAX_NOTE_CHARS - len(SCOPE_RULE) - 2]
    return f"{body}\n\n{SCOPE_RULE}"


def parse_diagnosis_output(
    text: str, *, facts: Mapping[str, Any], signals: Mapping[str, Any], tracked_paths: Iterable[str],
) -> dict[str, Any]:
    """Split the reply into narrative and the validated verdict from its last ```json block."""
    matches = list(_JSON_BLOCK.finditer(text))
    narrative = text.strip()
    data: object = None
    parse_error: str | None = "missing_json"
    if matches:
        block = matches[-1]
        narrative = (text[:block.start()] + text[block.end():]).strip()
        try:
            data = json.loads(block.group(1))
            parse_error = None if isinstance(data, dict) else "invalid_json"
        except (ValueError, RecursionError):
            parse_error = "invalid_json"
    result: dict[str, Any] = {
        "narrative": narrative, "category": "undetermined", "model_category": None, "category_overridden": None,
        "root_cause": "", "evidence": [], "recommended_action": None, "action_rejected": None,
        "parse_error": parse_error,
    }
    if not isinstance(data, dict):
        return result

    category = data.get("category")
    if category in CATEGORIES:
        result["category"] = result["model_category"] = category
    else:
        result["parse_error"] = "invalid_category"
    if category == "transient" and (signals["repeated_gate_failure"] or signals["out_of_scope_tests"]):
        result["category"] = "undetermined"
        result["category_overridden"] = "conflicts_with_signals"
    if isinstance(data.get("root_cause"), str):
        result["root_cause"] = data["root_cause"].strip()[:MAX_ROOT_CAUSE_CHARS]
    if isinstance(data.get("evidence"), list):
        result["evidence"] = [item.strip()[:200] for item in data["evidence"] if isinstance(item, str)][:20]
    result["recommended_action"], result["action_rejected"] = validate_recommended_action(
        data.get("recommended_action"), facts=facts, tracked_paths=tracked_paths,
    )
    return result


# ----------------------------------------------------------------------
# Prompts
# ----------------------------------------------------------------------


def validate_expression_style(style: object) -> dict[str, str]:
    if not isinstance(style, Mapping) or set(style) != set(EXPRESSION_STYLE_OPTIONS) or any(
        style[key] not in options for key, options in EXPRESSION_STYLE_OPTIONS.items()
    ):
        raise DiagnosisError("invalid_expression_style", "expression_style needs a valid tone, clarity and structure.")
    return {key: str(style[key]) for key in EXPRESSION_STYLE_OPTIONS}


def _style_section(style: Mapping[str, str]) -> str:
    lines = [f"- {key.capitalize()}: {_STYLE_TEXT[key][style[key]]}" for key in EXPRESSION_STYLE_OPTIONS]
    return "## Narrative style\n\nApply this style to the narrative only, never to the JSON block.\n" + "\n".join(lines)


def _language(locale: str) -> str:
    return "Simplified Chinese" if locale == "zh" else "English"


def _resolve_worktree_root(worktree_root: str | Path | None, repo: Path | None = None) -> Path | None:
    if worktree_root is None:
        return None
    raw = str(worktree_root).strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        if repo is None:
            return None
        path = repo.resolve() / path
    return path.resolve()


def _task_worktree_paths(store: StateStore, run_id: str) -> list[str]:
    return [
        str(task["worktree_path"])
        for task in store.get_tasks(run_id)
        if isinstance(task.get("worktree_path"), str) and str(task["worktree_path"]).strip()
    ]


def _milestone_worktree_paths(
    store: StateStore, run_id: str, worktree_root: str | Path | None,
) -> list[str]:
    if worktree_root is None or not str(worktree_root).strip():
        return []
    suffix = run_id[-6:]
    return [
        str(Path(worktree_root) / suffix / f"_ms_{milestone['id'].lower()}")
        for milestone in store.get_milestones(run_id)
        if milestone["status"] == TaskStatus.FAILED.value
    ]


def _path_prefix_regex(raw_path: str) -> str | None:
    cleaned = raw_path.strip().rstrip("/\\")
    if not cleaned:
        return None
    boundary = r"(?<![A-Za-z0-9_./\\-])"
    file_scheme = r"(?:file:/{2,3})?"
    drive_match = re.match(r"^([A-Za-z]):(?:[\\/](.*))?$", cleaned) or re.match(
        r"^/([A-Za-z])(?:/(.*))?$", cleaned
    )
    if drive_match:
        drive = re.escape(drive_match.group(1))
        parts = [p for p in re.split(r"[\\/]+", drive_match.group(2) or "") if p]
        if not parts:
            return None
        prefix = rf"{boundary}{file_scheme}(?:{drive}:[\\/]+|/{drive}[\\/]+)"
        return prefix + r"[\\/]+".join(re.escape(part) for part in parts)
    parts = [p for p in re.split(r"[\\/]+", cleaned) if p]
    if not parts:
        return None
    if cleaned.startswith(("\\\\", "//")):
        prefix = rf"{boundary}(?:file:/{{2,3}}|(?!(?<=:)//))(?:[\\/]{{2,}})"
    elif cleaned.startswith(("/", "\\")):
        prefix = rf"{boundary}(?:file:/{{2,3}}|(?!(?<=:)//))(?:[\\/]+)"
    else:
        prefix = boundary
    return prefix + r"[\\/]+".join(re.escape(part) for part in parts)


def _build_path_scrubber(
    *,
    worktree_paths: Iterable[str] = (),
    worktree_root: str | Path | None = None,
    repo: Path | None = None,
) -> Callable[[str], str] | None:
    """Build a scrubber stripping exact worktree paths, ``_merge_<seg>/``, and ``<root>/<seg>/<seg>/``."""
    exact_candidates: list[str] = []
    seen_exact: set[str] = set()
    for raw in worktree_paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        variants = [raw.strip().rstrip("/\\")]
        if re.match(r"^[A-Za-z]:[\\/]", variants[0]) or (
            variants[0].startswith("/") and not re.match(r"^/[A-Za-z](?:/|$)", variants[0])
        ):
            try:
                variants.append(str(Path(variants[0]).resolve()).rstrip("/\\"))
            except (OSError, RuntimeError, ValueError):
                pass
        for candidate in variants:
            key = candidate.replace("\\", "/").casefold()
            if candidate and key not in seen_exact:
                seen_exact.add(key)
                exact_candidates.append(candidate)
    exact_candidates.sort(key=len, reverse=True)

    exact_res = [regex for candidate in exact_candidates if (regex := _path_prefix_regex(candidate))]
    exact_slash = [rf"{regex}[\\/]+" for regex in exact_res]
    exact_bare = [rf"{regex}{_BARE_WORKTREE_END_RE}" for regex in exact_res]

    root_slash: list[str] = []
    root_candidates: list[str] = []
    seen_roots: set[str] = set()
    if worktree_root is not None:
        raw_root = str(worktree_root).strip().rstrip("/\\")
        if raw_root and re.match(r"^(?:[A-Za-z]:[\\/]|/)", raw_root):
            root_candidates.append(raw_root)
    resolved_root = _resolve_worktree_root(worktree_root, repo)
    if resolved_root is not None:
        root_candidates.append(str(resolved_root).rstrip("/\\"))
    for root_candidate in root_candidates:
        root_key = root_candidate.replace("\\", "/").casefold()
        if not root_candidate or root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        root_re = _path_prefix_regex(root_candidate)
        if root_re:
            root_slash.append(rf"{root_re}[\\/]+_merge_{_PATH_SEGMENT_RE}[\\/]+")
            root_slash.append(rf"{root_re}[\\/]+{_PATH_SEGMENT_RE}[\\/]+{_PATH_SEGMENT_RE}[\\/]+")

    if not exact_slash and not exact_bare and not root_slash:
        return None

    parts: list[str] = []
    if exact_slash:
        parts.append(rf"(?:{'|'.join(exact_slash)})(?P<rest_exact>{_PATH_TAIL_RE})")
    if exact_bare:
        parts.append(rf"(?:{'|'.join(exact_bare)})")
    if root_slash:
        parts.append(rf"(?:{'|'.join(root_slash)})(?P<rest_root>{_PATH_TAIL_RE})")
    pattern = re.compile("|".join(parts), re.IGNORECASE)

    def scrub(text: str) -> str:
        def _replace(match: re.Match[str]) -> str:
            groups = match.groupdict()
            rest = groups.get("rest_exact") or groups.get("rest_root") or ""
            return re.sub(r"[\\/]+", "/", rest)

        return pattern.sub(_replace, text)

    return scrub


def _scrub_value(value: Any, scrub: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, Mapping):
        return {key: _scrub_value(item, scrub) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item, scrub) for item in value]
    if isinstance(value, tuple):
        # Normalize tuples to lists to match the JSON representation emitted by _prompt_facts.
        return [_scrub_value(item, scrub) for item in value]
    return value


def _prompt_facts(
    facts: Mapping[str, Any],
    *,
    worktree_paths: Iterable[str] = (),
    worktree_root: str | Path | None = None,
    repo: Path | None = None,
    scrub: Callable[[str], str] | None = None,
) -> str:
    # Usage counters change with every metered call, so the model sees only the failure itself.
    visible: dict[str, Any] = {key: value for key, value in facts.items() if key != "limit_state"}
    scrubber = scrub or _build_path_scrubber(
        worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    if scrubber is not None:
        visible = _scrub_value(visible, scrubber)
    return json.dumps(visible, ensure_ascii=False, indent=2)


def rfc_locale(run: Mapping[str, Any], run_dir: Path) -> str:
    """The narrative language for an engine-started diagnosis: Chinese when the RFC is."""
    snapshot = read_rfc_snapshot(dict(run), run_dir)
    text = snapshot["text"] if snapshot else ""
    return "zh" if any("一" <= char <= "鿿" for char in text) else "en"


def build_diagnosis_prompt(
    facts: Mapping[str, Any], signals: Mapping[str, Any], *, locale: str, expression_style: Mapping[str, str],
    last_outputs: Mapping[str, str], rfc_excerpt: str,
    worktree_paths: Iterable[str] = (), worktree_root: str | Path | None = None, repo: Path | None = None,
) -> str:
    outputs = "\n\n".join(
        f"### {task_id}\n\n```text\n{text}\n```" for task_id, text in last_outputs.items()
    ) or "(none recorded)"
    prompt_facts = _prompt_facts(
        facts, worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    return (
        f"{_READ_ONLY_SCOPE_INSTRUCTION}\n\n"
        "# Failure diagnosis (read-only)\n\n"
        "A VibeBaton run FAILED. Diagnose why. Your working directory is a read-only checkout of the failed "
        "milestone. You may read files. Do not run code, tests or shell commands, and do not create, edit "
        "or delete any file: any write voids this diagnosis.\n\n"
        "## Output contract\n\n"
        f"1. A Markdown narrative in {_language(locale)} for the project owner: what failed, the most likely "
        "root cause, the evidence, and what to do next. The Studio shows times, counts, exit codes, durations "
        "and costs from the run record; do not restate them as facts.\n"
        "2. Exactly one fenced ```json block at the end, with English values:\n\n"
        "```text\n"
        '{"category": "transient" | "deterministic" | "undetermined",\n'
        ' "root_cause": "at most 300 characters",\n'
        ' "evidence": ["event:<id>" or "path:line", ...],\n'
        ' "recommended_action": {"kind": "retry" | "retry_with_scope" | "retry_with_gate_timeout" | '
        '"stop_and_replan" | "none", "task_id": "...", "add_paths": ["repo/relative/file.py"], '
        '"gate_timeout_sec": 3600, "note": "guidance for the next attempt"}}\n'
        "```\n\n"
        "- transient: a plain retry will likely pass (provider error, flaky environment).\n"
        "- deterministic: it fails again until the scope or plan changes.\n"
        "- undetermined: the record is not enough to tell (for example truncated output).\n"
        "- A failed milestone whose last repair round stalled or timed out is usually transient: recommend `retry`.\n"
        "- A failed milestone rejected by review whose last repair round did not stall or time out: "
        "use `latest_review.blocking_issues` to decide whether the fixes fit the RFC. If they do, recommend `retry` "
        "and put the issues the next repair round must fix first in `note`, quoting the review, within the note "
        "limit; the category may be deterministic. If the scope or plan must change, recommend `stop_and_replan`.\n"
        "- For a milestone-level failure (no failed tasks), omit `task_id` in `recommended_action`.\n"
        "- retry_with_scope adds concrete tracked files to the failed task's allowed_paths: no globs, "
        "no directories. Update the added files only where the task's required behavior makes an assertion "
        "obsolete; never weaken or delete assertions to hide a regression.\n"
        f"- retry_with_gate_timeout only when the task's latest gate exited 124; at most {MAX_GATE_TIMEOUT_SEC} seconds.\n\n"
        f"{_style_section(expression_style)}\n\n"
        "## Run facts (from the run record)\n\n"
        f"```json\n{prompt_facts}\n```\n\n"
        "## Deterministic signals\n\n"
        f"```json\n{json.dumps(signals, ensure_ascii=False, indent=2)}\n```\n\n"
        "## Last execution output of each failed task or milestone repair (tail)\n\n"
        f"{outputs}\n\n"
        "## RFC excerpt\n\n"
        f"{rfc_excerpt or '(no RFC snapshot)'}\n"
    )


def build_chat_prompt(
    facts: Mapping[str, Any], report_markdown: str, history: list[dict[str, Any]], message: str, *,
    locale: str, expression_style: Mapping[str, str],
    worktree_paths: Iterable[str] = (), worktree_root: str | Path | None = None, repo: Path | None = None,
) -> str:
    turns = "\n\n".join(
        f"**{'Owner' if turn['role'] == 'user' else 'Assistant'}:**\n{turn['content']}" for turn in history
    ) or "(no earlier turns)"
    prompt_facts = _prompt_facts(
        facts, worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    return (
        f"{_READ_ONLY_SCOPE_INSTRUCTION}\n\n"
        "# Failure diagnosis follow-up (read-only)\n\n"
        "You answer the project owner's questions about a failed VibeBaton run. You have no repository "
        "access and cannot change anything; any action is confirmed by the owner in the Studio. Answer in "
        f"{_language(locale)} Markdown. Take numbers only from the run facts below.\n\n"
        f"{_style_section(expression_style)}\n\n"
        "## Run facts (from the run record, regenerated for this turn)\n\n"
        f"```json\n{prompt_facts}\n```\n\n"
        "## Diagnosis report\n\n"
        f"{report_markdown}\n\n"
        "## Conversation so far\n\n"
        f"{turns}\n\n"
        "## Owner's new question\n\n"
        f"{message}\n"
    )


# ----------------------------------------------------------------------
# Running a diagnosis
# ----------------------------------------------------------------------


def _diagnosis_dir(run_dir: Path, diagnosis_id: str) -> Path:
    if not is_worktree_id(diagnosis_id):
        raise ValueError(f"Invalid diagnosis ID {diagnosis_id!r}")
    return run_dir / "diagnosis" / diagnosis_id


def _log_skipped(store: StateStore, run_id: str, reason: str, trigger: str, epoch: int, **extra: Any) -> None:
    store.record_diagnosis_request(
        run_id, SKIPPED, actor="engine" if trigger == "auto" else "human",
        message=f"Failure diagnosis skipped: {reason}",
        payload={"reason": reason, "failure_epoch": epoch, "trigger": trigger, **extra},
    )


def _limit_reached(events: list[dict[str, Any]]) -> bool:
    return compute_run_limit_state(events)["reached"] is not None


def _auto_attempted(events: list[dict[str, Any]], epoch: int) -> bool:
    return any(
        event.get("kind") in (STARTED, SKIPPED) and _payload(event).get("trigger") == "auto"
        and _payload(event).get("failure_epoch") == epoch
        for event in events
    )


def next_diagnosis_id(
    run_id: str, status: str, events: list[dict[str, Any]], trigger: str, epoch: int,
) -> tuple[int, str] | None:
    """Recheck after model selection under the same writer lock that will append the start."""
    automatic = trigger == "auto"
    if status != RunStatus.FAILED.value or failure_epoch(events) != epoch:
        if automatic:
            return None
        if status != RunStatus.FAILED.value:
            raise DiagnosisError("run_not_failed", f"Run {run_id} is not FAILED")
        raise DiagnosisError("diagnosis_stale", f"The failure of run {run_id} has changed")
    if automatic and _auto_attempted(events, epoch):
        return None
    entries = diagnosis_entries(events, True)
    if any(e["status"] == "running" and (not automatic or not e["superseded"]) for e in entries):
        if automatic:
            return None
        raise DiagnosisError("diagnosis_in_progress", f"Run {run_id} already has a diagnosis in progress")
    number = 1 + sum(e["kind"] == STARTED for e in events)
    occupied = {entry["diagnosis_id"] for entry in entries}
    while f"diagnosis_{number}" in occupied:
        number += 1
    return number, f"diagnosis_{number}"


def phase_limit_paused(store: StateStore, run_id: str) -> bool:
    """带标记的运行在诊断或追问中触顶后停在 PAUSED，入口按触顶拒绝，而不是报「未失败」。"""
    run = store.get_run(run_id)
    return bool(run and run["status"] == RunStatus.PAUSED.value and store.unattended_snapshot(run_id)
                and compute_run_limit_state(store.get_events(run_id, limit=-1))["limit_pause"])


def _reserve(store: StateStore, run_id: str, provider: str, model: str, artifact_key: str, purpose: str,
             epoch: int = 0, *, save_prompt: Callable[[], None] | None = None) -> dict:
    """写入 role_invoked。带标记的运行由同一事务预占，触顶时抛出 RunLimitPause。

    返回调用身份，结算回执须原样带上；不带标记的运行保持旧载荷并返回空字典。
    """
    identity = {}
    if store.unattended_snapshot(run_id) is not None:
        identity = dict(call_id=uuid.uuid4().hex, purpose=purpose, role=ROLE, provider=provider, model=model,
                        artifact_key=artifact_key, failure_epoch=epoch)
    store.record_diagnosis_request(
        run_id, "role_invoked", actor=f"{ROLE}:{model}", message=f"Invoking {ROLE} ({provider}/{model})",
        payload=identity or {"artifact_key": artifact_key}, save_prompt=save_prompt,
    )
    return identity


def start_failure_diagnosis(
    store: StateStore,
    cfg: BatonConfig,
    repo: Path,
    run_id: str,
    *,
    trigger: str,
    target: dict[str, Any] | None,
    locale: str,
    expression_style: Mapping[str, str] | None = None,
    credentials_path: Path | None = None,
    provider_ready: Callable[[str], bool] | None = None,
    expected_epoch: int | None = None,
) -> DiagnosisStart:
    """Check the run and its limits, pick a target and write ``failure_diagnosis_started``.

    Raises ``RunTerminalError`` for an archive, ``DiagnosisError("run_not_failed")`` or ``DiagnosisSkipped``.
    """
    run = store.get_run(run_id)
    if run and run["archived_at"] is not None:
        raise RunTerminalError(run_id, "ARCHIVED")
    if run is None or run["status"] != RunStatus.FAILED.value:
        if phase_limit_paused(store, run_id):
            raise DiagnosisSkipped("limit_reached")
        raise DiagnosisError("run_not_failed", f"Run {run_id} is not FAILED")
    events = store.get_events(run_id, limit=-1)
    epoch = failure_epoch(events)
    if expected_epoch is not None and epoch != expected_epoch:
        raise DiagnosisError("diagnosis_stale", f"The failure of run {run_id} has changed")
    if _limit_reached(events):
        _log_skipped(store, run_id, "limit_reached", trigger, epoch)
        raise DiagnosisSkipped("limit_reached")
    facts = failure_facts(store, run_id)
    if target is None:
        target = pick_diagnosis_target(
            cfg, repo, failed_models(facts), provider_ready=provider_ready, credentials_path=credentials_path,
            run_specs=json.loads(run["model_overrides_json"] or "{}").values(),
            subscription_only=run_subscription_only(events, cfg),
        )
        if target is None:
            _log_skipped(store, run_id, "no_read_only_target", trigger, epoch)
            raise DiagnosisSkipped("no_read_only_target")
    identity = store.record_diagnosis_request(
        run_id, STARTED, actor="engine" if trigger == "auto" else "human",
        payload={"trigger": trigger, "target": target["spec"], "failure_epoch": epoch},
    )
    if identity is None:
        raise DiagnosisSkipped("concurrent_request")
    number, diagnosis_id = identity
    return DiagnosisStart(
        run_id=run_id, diagnosis_id=diagnosis_id, number=number, trigger=trigger, target=dict(target),
        failure_epoch=epoch, locale=locale, expression_style=dict(expression_style or DEFAULT_EXPRESSION_STYLE),
        facts=facts, unattended=any(e["kind"] == SNAPSHOT_EVENT for e in events),
    )


def _start_point(repo: Path, run: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    """The failed milestone's branch, else the run branch, else HEAD."""
    failed_branches = [m["branch_name"] for m in facts["milestones"] if m["status"] == TaskStatus.FAILED.value]
    task_milestones = {task["milestone_id"] for task in facts["failed_tasks"]}
    failed_branches += [m["branch_name"] for m in facts["milestones"] if m["milestone_id"] in task_milestones]
    if run.get("start_sha"):
        failed_branches.append(f"baton/runs/{run['id']}")
    for branch in failed_branches:
        if not branch:
            continue
        try:
            return resolve_ref_sha(repo, f"refs/heads/{branch}")
        except GitError:
            continue
    return "HEAD"


def _settle(
    store: StateStore, run_id: str, provider: ProviderConfig, model: str, identity: dict, res: CLIResult,
) -> None:
    payload = completion_payload(res, provider, model, ROLE)
    if identity:
        rejected = is_launch_rejection(provider, res)
        payload.update(identity, failure_kind="template_error" if rejected else res.failure_kind)
    store.log_event(
        run_id, "role_completed", actor=f"{ROLE}:{model}",
        message=f"Completed {ROLE} ({provider.name}/{model}) in {float(res.duration_sec):.1f}s ({res.status})",
        payload=payload,
    )


async def _invoke_metered(
    store: StateStore, cfg: BatonConfig, run_id: str, run_dir: Path, provider: ProviderConfig, model: str,
    prompt: str, cwd: Path, artifact_key: str, *, credentials_path: Path | None, cli_executor: CliExecutor | None,
    epoch: int = 0,
) -> CLIResult:
    """One metered call, recorded like an engine dispatch (``role_invoked`` / ``role_completed``)."""
    prompt_file = run_dir / "prompts" / f"{artifact_key}.md"
    output_file = run_dir / "out" / f"{artifact_key}.json"
    identity = _reserve(store, run_id, provider.name, model, artifact_key, "diagnosis", epoch)
    started = None
    try:
        transport_model, effort = model, None
        if provider.type == "http":
            transport_model, _, effort_suffix = model.partition("@")
            effort = effort_suffix or None
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(prompt, encoding="utf-8")
        else:
            from .engine import _panel_read_only_provider

            provider = _panel_read_only_provider(provider, read_only_cli_flags(provider))
        started = time.monotonic()
        res = await invoke_with_receipt(
            invoke_provider, provider, bool(identity), model=transport_model, effort=effort, prompt=prompt, cwd=cwd, prompt_file=prompt_file,
            output_file=output_file, credentials_path=credentials_path, cli_executor=cli_executor,
            pricing_settings=cfg.pricing, default_stall_timeout=cfg.daemon.default_stall_timeout_sec,
            default_hard_timeout=cfg.daemon.default_hard_timeout_sec,
            extra_env={"VIBEBATON_RUN_ID": run_id, "VIBEBATON_ROLE": ROLE, "VIBEBATON_TASK_ID": "",
                       "VIBEBATON_MILESTONE_ID": ""},
            # 带标记的运行需要启动失败的证据，才能退回预占。
            **({"recover_startup_errors": True} if identity else {}),
        )
    except BaseException as exc:
        if started is None or not isinstance(exc, Exception):
            if identity:
                kind = "template_error" if started is None else "interrupted"
                elapsed = 0 if started is None else time.monotonic() - started
                aborted = CLIResult("error", -1, "", "", elapsed, [], failure_kind=kind, **interrupted_cli_usage(exc))
                _settle(store, run_id, provider, model, identity, aborted)
            raise
        res = CLIResult("error", -1, "", f"{type(exc).__name__}: {exc}", time.monotonic() - started, [],
                        failure_kind=interruption_kind(exc) if identity else "", **interrupted_cli_usage(exc))
    # A local reply-write failure must not strand an already billed invocation.
    if identity:
        _settle(store, run_id, provider, model, identity, res)
    if res.text.strip() and not (output_file.is_file() and output_file.stat().st_size):
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(res.text, encoding="utf-8")
    if not identity:
        _settle(store, run_id, provider, model, identity, res)
    return res


def _last_outputs(
    run_dir: Path,
    facts: Mapping[str, Any],
    limit: int = 3000,
    *,
    worktree_paths: Iterable[str] = (),
    worktree_root: str | Path | None = None,
    repo: Path | None = None,
    scrub: Callable[[str], str] | None = None,
) -> dict[str, str]:
    scrubber = scrub or _build_path_scrubber(
        worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    outputs = {}
    for task in facts["failed_tasks"]:
        keys = [call["artifact_key"] for call in task["executions"] if _execution_call(call)]
        if keys and is_worktree_id(keys[-1]):
            blob = _read_bounded(run_dir / "out" / f"{keys[-1]}.json", tail=True)
            if blob and blob["text"].strip():
                text = blob["text"].strip()[-limit:]
                outputs[task["task_id"]] = scrubber(text) if scrubber is not None else text
    for milestone in facts.get("milestones", ()):
        key = milestone.get("last_fix_artifact_key")
        if isinstance(key, str) and is_worktree_id(key):
            blob = _read_bounded(run_dir / "out" / f"{key}.json", tail=True)
            if blob and blob["text"].strip():
                text = blob["text"].strip()[-limit:]
                outputs[f"milestone:{milestone['milestone_id']}"] = (
                    scrubber(text) if scrubber is not None else text
                )
    return outputs


def _tracked_paths(repo: Path, start_point: str) -> set[str]:
    try:
        return set(_git_paths(repo, ["ls-tree", "-r", "-z", "--name-only", start_point]))
    except (GitError, OSError):
        return set()


def is_superseded(store: StateStore, run_id: str, epoch: int) -> bool:
    run = store.get_run(run_id)
    return (run is None or run["status"] != RunStatus.FAILED.value
            or failure_epoch(store.get_events(run_id, limit=-1)) != epoch)


async def _phase_attention(store: StateStore, cfg: BatonConfig, run_id: str, credentials_path: Path | None) -> None:
    from .engine import _RunAttention

    await _RunAttention(store, lambda: cfg, credentials_path)._phase_attention(run_id, stopping=True)


async def finish_failure_diagnosis(
    store: StateStore,
    cfg: BatonConfig,
    repo: Path,
    start: DiagnosisStart,
    *,
    credentials_path: Path | None = None,
    cli_executor: CliExecutor | None = None,
) -> dict[str, Any] | None:
    """Call the model in an isolated read-only checkout and record the outcome.

    Returns the saved result, or ``None`` after writing ``failure_diagnosis_failed``. A checkout
    that is dirty after the call voids the result: nothing is saved and its output is deleted.
    """
    try:
        return await _finish(store, cfg, repo, start, credentials_path=credentials_path, cli_executor=cli_executor)
    except Exception as exc:  # noqa: BLE001 - a started diagnosis always gets an outcome event
        _LOGGER.exception("Failure diagnosis %s of run %s crashed", start.diagnosis_id, start.run_id)
        store.log_event(
            start.run_id, FAILED, actor="engine" if start.trigger == "auto" else "human",
            message=f"Failure diagnosis {start.diagnosis_id} failed: {type(exc).__name__}",
            payload={"diagnosis_id": start.diagnosis_id, "reason": "provider_error"},
        )
        return None
    finally:
        if start.unattended and start.trigger == "manual":
            await _phase_attention(store, cfg, start.run_id, credentials_path)


async def _finish(
    store: StateStore, cfg: BatonConfig, repo: Path, start: DiagnosisStart, *,
    credentials_path: Path | None, cli_executor: CliExecutor | None,
) -> dict[str, Any] | None:
    run_id, key = start.run_id, start.diagnosis_id
    actor = "engine" if start.trigger == "auto" else "human"
    run_dir = run_directory(repo, run_id)

    def fail(reason: str, detail: str = "") -> None:
        store.log_event(
            run_id, FAILED, actor=actor,
            message=f"Failure diagnosis {key} failed: {reason}" + (f" ({detail[:300]})" if detail else ""),
            payload={"diagnosis_id": key, "reason": reason},
        )

    provider = cfg.providers.get(start.target["provider"])
    run = store.get_run(run_id)
    if provider is None or run is None:
        fail("provider_error", "The target provider is no longer configured")
        return None
    if run["archived_at"] is not None:
        fail("diagnosis_stale")
        return None
    signals = failure_signals(start.facts)
    snapshot = read_rfc_snapshot(run, run_dir)
    worktree_paths = _task_worktree_paths(store, run_id)
    worktree_root = _resolve_worktree_root(cfg.daemon.worktree_root, repo)
    worktree_paths.extend(_milestone_worktree_paths(store, run_id, worktree_root))
    last_outputs = _last_outputs(
        run_dir, start.facts, worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    prompt = build_diagnosis_prompt(
        start.facts, signals, locale=start.locale, expression_style=start.expression_style,
        last_outputs=last_outputs, rfc_excerpt=(snapshot["text"] if snapshot else "")[:6000],
        worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
    )
    start_point = _start_point(repo, run, start.facts)
    tree = prepare_isolated_worktree(repo, run_id, "diagnosis", f"d{start.number}", start_point=start_point)
    if isinstance(tree, IsolationError):
        fail("isolation_error", tree.reason)
        return None

    reason: str | None = None
    detail = ""
    res: CLIResult | None = None
    try:
        res = await _invoke_metered(
            store, cfg, run_id, run_dir, provider, start.target["model"], prompt, tree.path, key,
            credentials_path=credentials_path, cli_executor=cli_executor, epoch=start.failure_epoch,
        )
        if tree_is_dirty(tree):
            reason = "read_only_violation"
        elif res.status != "ok":
            reason, detail = "provider_error", res.failure_excerpt(300)
    except asyncio.CancelledError:
        if store.unattended_snapshot(run_id):
            fail("interrupted")
        raise
    except RunLimitPause:
        reason = "limit_reached"
    except RunTerminalError:
        reason = "diagnosis_stale"
    except DiagnosisError as exc:
        reason = exc.code
    except IsolationError as exc:
        reason, detail = "isolation_error", exc.reason
    finally:
        try:
            reset_and_remove(tree)
        except IsolationError as exc:
            reason, detail = reason or "isolation_error", detail or exc.reason
    if reason in ("read_only_violation", "isolation_error"):
        # The transport may also have copied the reply outside the checkout.
        (run_dir / "out" / f"{key}.json").unlink(missing_ok=True)
    if reason is not None:
        fail(reason, detail)
        return None

    assert res is not None
    # The model reads files in its isolated checkout; link them repo-relative, as the prompt shows them.
    reply_scrubber = _build_path_scrubber(worktree_paths=[str(tree.path)])
    reply = reply_scrubber(res.text) if reply_scrubber is not None else res.text
    parsed = parse_diagnosis_output(
        reply, facts=start.facts, signals=signals, tracked_paths=_tracked_paths(repo, start_point),
    )
    if not parsed["narrative"] and parsed["parse_error"]:
        fail("invalid_output", "The reply had no narrative and no valid JSON verdict")
        return None

    narrative = parsed.pop("narrative")
    superseded = is_superseded(store, run_id, start.failure_epoch)
    result = {
        "diagnosis_id": key, "trigger": start.trigger, "target": start.target["spec"],
        "heterogeneous": start.target["heterogeneous"], "failure_epoch": start.failure_epoch,
        "superseded": superseded, "locale": start.locale, "expression_style": start.expression_style,
        **parsed, "facts": start.facts, "signals": signals, "completed_at": time.time(),
    }
    directory = _diagnosis_dir(run_dir, key)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.md").write_text(narrative + "\n", encoding="utf-8")
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    store.log_event(
        run_id, COMPLETED, actor=actor,
        message=f"Failure diagnosis {key}: {parsed['category']}",
        payload={
            "diagnosis_id": key, "category": parsed["category"], "recommended_action": parsed["recommended_action"],
            "root_cause": parsed["root_cause"], "heterogeneous": start.target["heterogeneous"],
            **({"evidence": parsed["evidence"]} if start.unattended else {}),
            "report_path": f"diagnosis/{key}/report.md", "failure_epoch": start.failure_epoch, "superseded": superseded, "target": start.target["spec"],
        },
    )
    return result


async def run_failure_diagnosis(
    store: StateStore,
    cfg: BatonConfig,
    repo: Path,
    run_id: str,
    *,
    trigger: str,
    target: dict[str, Any] | None,
    locale: str,
    expression_style: Mapping[str, str] | None,
    credentials_path: Path | None = None,
    cli_executor: CliExecutor | None = None,
    provider_ready: Callable[[str], bool] | None = None,
    expected_epoch: int | None = None,
) -> dict[str, Any] | None:
    """Start and finish one diagnosis; ``None`` when it was skipped or failed (see its events)."""
    try:
        start = start_failure_diagnosis(
            store, cfg, repo, run_id, trigger=trigger, target=target, locale=locale,
            expression_style=expression_style, credentials_path=credentials_path, provider_ready=provider_ready,
            expected_epoch=expected_epoch,
        )
    except (DiagnosisSkipped, RunTerminalError):
        return None
    except DiagnosisError as exc:
        if trigger == "auto" and exc.code in {"run_not_failed", "diagnosis_stale"}:
            return None
        raise
    return await finish_failure_diagnosis(
        store, cfg, repo, start, credentials_path=credentials_path, cli_executor=cli_executor,
    )


async def auto_diagnose_failed_run(
    store: StateStore,
    cfg: BatonConfig,
    repo: Path,
    run_id: str,
    *,
    credentials_path: Path | None = None,
    cli_executor: CliExecutor | None = None,
    provider_ready: Callable[[str], bool] | None = None,
) -> dict[str, Any] | None:
    """The engine's diagnosis after a run turned FAILED: at most once per failure epoch."""
    run = store.get_run(run_id)
    if run is None or run["status"] != RunStatus.FAILED.value or run["archived_at"] is not None:
        return None
    events = store.get_events(run_id, limit=-1)
    epoch = failure_epoch(events)
    if _auto_attempted(events, epoch):
        return None
    if not cfg.diagnosis.auto_on_failure:
        try:
            _log_skipped(store, run_id, "disabled", "auto", epoch)
        except RunTerminalError:
            pass  # Archived while checking this failure epoch.
        return None
    return await run_failure_diagnosis(
        store, cfg, repo, run_id, trigger="auto", target=None, expected_epoch=epoch,
        locale=rfc_locale(run, run_directory(repo, run_id)), expression_style=None,
        credentials_path=credentials_path, cli_executor=cli_executor, provider_ready=provider_ready,
    )


# ----------------------------------------------------------------------
# Reading diagnoses and chatting about them
# ----------------------------------------------------------------------


def list_diagnoses(store: StateStore, run_id: str, *, now: float | None = None) -> list[dict[str, Any]]:
    """Every diagnosis of the run from its events, oldest first."""
    events = store.get_events(run_id, limit=-1)
    run = store.get_run(run_id)
    return diagnosis_entries(events, run is not None and run["status"] == RunStatus.FAILED.value, now=now)


def diagnosis_entries(
    events: list[dict[str, Any]], failed_now: bool, *, now: float | None = None,
) -> list[dict[str, Any]]:
    """Use one event snapshot for both the displayed state and retry validation."""
    epoch = failure_epoch(events)
    now = time.time() if now is None else now
    entries: dict[str, dict[str, Any]] = {}
    for event in events:
        kind = event.get("kind")
        payload = _payload(event)
        diagnosis_id = payload.get("diagnosis_id")
        if kind == STARTED and isinstance(diagnosis_id, str):
            entries[diagnosis_id] = {
                "diagnosis_id": diagnosis_id, "trigger": payload.get("trigger"), "status": "running",
                "category": None, "root_cause": None, "recommended_action": None, "heterogeneous": None, "reason": None,
                "target": payload.get("target"), "failure_epoch": payload.get("failure_epoch"),
                "created_at": event["created_at"], "completed_at": None,
            }
        elif kind in (COMPLETED, FAILED) and diagnosis_id in entries:
            entry = entries[diagnosis_id]
            entry["completed_at"] = event["created_at"]
            if kind == COMPLETED:
                entry.update(status="completed", category=payload.get("category"),
                             root_cause=payload.get("root_cause"), recommended_action=payload.get("recommended_action"),
                             heterogeneous=payload.get("heterogeneous"))
            else:
                entry.update(status="failed", reason=payload.get("reason"))
    for entry in entries.values():
        if entry["status"] == "running" and now - float(entry["created_at"]) > _STALE_AFTER_SEC:
            entry.update(status="failed", reason="interrupted")
        entry["superseded"] = not failed_now or entry["failure_epoch"] != epoch
    return list(entries.values())


def read_report(repo: Path, run_id: str, diagnosis_id: str) -> str | None:
    blob = _read_bounded(_diagnosis_dir(run_directory(repo, run_id), diagnosis_id) / "report.md")
    return blob["text"] if blob else None


def read_result(repo: Path, run_id: str, diagnosis_id: str) -> dict[str, Any] | None:
    # A structured result includes the full facts snapshot. A preview prefix cannot establish its identity.
    path = _diagnosis_dir(run_directory(repo, run_id), diagnosis_id) / "result.json"
    blob = _read_bounded(path, limit=_MAX_RESULT_BYTES, strict=True)
    if not blob or blob["truncated"]:
        return None
    try:
        data = json.loads(blob["text"])
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _chat_target(result: dict[str, Any], entry: dict[str, Any], run_id: str) -> tuple[str, str] | None:
    """Honor explicit bindings without requiring optional metadata in older results."""
    facts = result.get("facts", {})
    run = facts.get("run", {}) if isinstance(facts, dict) else None
    if not isinstance(run, dict) or any(row.get("run_id", run_id) != run_id for row in (result, run)):
        return None
    for key in ("diagnosis_id", "trigger", "target"):
        if key in result and entry.get(key) is not None and result[key] != entry[key]:
            return None
    for row in (result, facts):
        if "failure_epoch" in row and (
            type(row["failure_epoch"]) is not int or row["failure_epoch"] != entry["failure_epoch"]
        ):
            return None
    target = result.get("target")
    if not isinstance(target, str):
        return None
    provider, _, model = target.partition(":")
    return (provider, model) if provider.strip() and model.strip() else None


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_reparse_tag", 0))


def read_chat(repo: Path, run_id: str, diagnosis_id: str) -> list[dict[str, Any]]:
    run_dir = run_directory(repo, run_id)
    diag_dir = _diagnosis_dir(run_dir, diagnosis_id)
    path = diag_dir / "chat.jsonl"
    try:
        if any(_is_reparse_or_symlink(p) for p in (run_dir / "diagnosis", diag_dir, path)):
            return []
        if os.path.normcase(str(path.resolve())) != os.path.normcase(str(path.absolute())) or not path.is_file():
            return []
        with path.open("rb") as handle:
            data = handle.read(_MAX_CHAT_BYTES + 1)
    except (OSError, RuntimeError, ValueError):
        return []
    if len(data) > _MAX_CHAT_BYTES:
        data = data[:_MAX_CHAT_BYTES]
        # Drop any partial final line caused by the byte cap.
        last_nl = data.rfind(b"\n")
        data = data[:last_nl] if last_nl >= 0 else b""
    # Split only at CR/LF. Unicode separators in a pasted question are legal JSON string content.
    lines = data.splitlines()
    turns = []
    for line in lines:
        try:
            turn = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            continue
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str):
            turns.append(turn)
    return turns


def _next_chat_turn(history: list[dict[str, Any]], events: list[dict[str, Any]], diagnosis_id: str) -> int:
    # A damaged line can leave either half of a turn. Never reuse an already recorded artifact key.
    last, previous = 0, None
    for row in history:
        if row["role"] == "user" or previous != "user":
            last += 1
        previous = row["role"]
    for event in events:
        if event["kind"] == CHAT_TURN:
            payload = _payload(event)
            turn = payload.get("turn")
            if payload.get("diagnosis_id") == diagnosis_id and type(turn) is int:
                last = max(last, turn)
    return last + 1


def diagnosis_overview(store: StateStore, repo: Path, run_id: str, *, diagnosis_id: str | None = None) -> dict[str, Any]:
    """Facts, signals and the diagnoses of a run; report and chat for the chosen (default: current) one."""
    snapshot = store.failure_snapshot(run_id)
    facts = _failure_facts(snapshot)
    entries = diagnosis_entries(snapshot.events, snapshot.run["status"] == RunStatus.FAILED.value)
    in_epoch = [entry for entry in entries if entry["failure_epoch"] == facts["failure_epoch"]]
    current_id = (in_epoch or entries or [{}])[-1].get("diagnosis_id")
    chosen = current_id
    if diagnosis_id is not None:
        if diagnosis_id not in {entry["diagnosis_id"] for entry in entries}:
            raise DiagnosisError("unknown_diagnosis", f"Run {run_id} has no diagnosis {diagnosis_id!r}")
        chosen = diagnosis_id
    status = next((entry["status"] for entry in entries if entry["diagnosis_id"] == chosen), None)
    latest_skip = None
    for event in snapshot.events:
        if event.get("kind") == SKIPPED:
            payload = _payload(event)
            if payload.get("failure_epoch") == facts["failure_epoch"]:
                latest_skip = {"reason": payload.get("reason"), "trigger": payload.get("trigger"),
                               "created_at": event["created_at"]}
        elif event.get("kind") == STARTED and _payload(event).get("failure_epoch") == facts["failure_epoch"]:
            latest_skip = None
    return {
        "facts": facts,
        "signals": failure_signals(facts),
        "diagnoses": entries,
        "current_id": current_id,
        "selected_id": chosen,
        "report_markdown": read_report(repo, run_id, chosen) if chosen and status == "completed" else None,
        "chat": read_chat(repo, run_id, chosen) if chosen and status == "completed" else [],
        "skipped": latest_skip,
    }


def _chat_lock(repo: Path, run_id: str, diagnosis_id: str) -> threading.Lock:
    with _CHAT_LOCKS_LOCK:
        return _CHAT_LOCKS.setdefault((str(repo.resolve()), run_id, diagnosis_id), threading.Lock())


def _chat_request(provider: ProviderConfig, prompt: str) -> tuple[ProviderConfig, str, str]:
    """Use the same launcher allowlist as dispatch_read_only, discarding every execution-role argument."""
    from .rfc_format import _read_only_cli_args

    if provider.type == "http":
        return provider, prompt, ""
    if provider.type != "cli" or not provider.command:
        raise ValueError("The selected provider has no read-only transport.")
    executable = provider.command[0]
    tool = Path(executable.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        tool = tool.removesuffix(suffix)
    args = _read_only_cli_args(tool, provider.name)
    if args is None:
        raise ValueError("The selected CLI has no read-only launcher.")
    provider = replace(provider, command=[executable, *args], prompt_via="stdin")
    if tool == "claude":
        provider = replace(provider, env={
            **provider.env, "CLAUDE_CODE_DISABLE_LEGACY_MODEL_REMAP": "1",
            "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1", "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
        })
    elif tool == "agy":
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    return provider, prompt, tool


def run_diagnosis_chat(
    store: StateStore,
    cfg: BatonConfig,
    repo: Path,
    run_id: str,
    diagnosis_id: str,
    message: str,
    *,
    locale: str,
    expression_style: Mapping[str, str] | None = None,
    credentials_path: Path | None = None,
    dispatch: Callable[..., tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """One synchronous, metered chat turn about a completed, current diagnosis.

    The model gets fresh facts, the report and the saved history, in a temporary directory.
    Raises ``DiagnosisError`` (``unknown_diagnosis``, ``diagnosis_stale``, ``provider_error``) or
    ``DiagnosisSkipped("limit_reached")``.
    """
    entry = next((e for e in list_diagnoses(store, run_id) if e["diagnosis_id"] == diagnosis_id), None)
    if entry is None or entry["status"] != "completed":
        raise DiagnosisError("unknown_diagnosis", f"Run {run_id} has no completed diagnosis {diagnosis_id!r}")
    if entry["superseded"]:
        if phase_limit_paused(store, run_id):
            raise DiagnosisSkipped("limit_reached")
        raise DiagnosisError("diagnosis_stale", f"Diagnosis {diagnosis_id} no longer matches the run's failure")
    result = read_result(repo, run_id, diagnosis_id)
    if result is None:
        raise DiagnosisError(
            "unknown_diagnosis", f"Diagnosis {diagnosis_id} requires a complete result.json of at most 2 MiB",
        )
    saved_target = _chat_target(result, entry, run_id)
    if saved_target is None:
        raise DiagnosisError("unknown_diagnosis", f"Saved result does not match diagnosis {diagnosis_id} of run {run_id}")
    report = read_report(repo, run_id, diagnosis_id)
    if report is None:
        raise DiagnosisError("unknown_diagnosis", f"Diagnosis {diagnosis_id} has no saved report")
    provider_name, model = saved_target
    provider = cfg.providers.get(provider_name)
    if provider is None:
        raise DiagnosisError("provider_error", f"Provider {provider_name!r} is no longer configured")
    from . import cli_runner
    from .rfc_format import _agy_markdown, dispatch_read_only

    with _chat_lock(repo, run_id, diagnosis_id):
        snapshot = store.failure_snapshot(run_id)
        events = snapshot.events
        if _limit_reached(events):
            _log_skipped(store, run_id, "limit_reached", "chat", failure_epoch(events), diagnosis_id=diagnosis_id)
            raise DiagnosisSkipped("limit_reached")
        history = read_chat(repo, run_id, diagnosis_id)
        turn = _next_chat_turn(history, events, diagnosis_id)
        artifact_key = f"{diagnosis_id}_chat_{turn}"
        facts = _failure_facts(snapshot)
        # A retry can finish while this question waits for the preceding turn.
        if facts["run"]["status"] != RunStatus.FAILED.value or facts["failure_epoch"] != entry["failure_epoch"]:
            raise DiagnosisError("diagnosis_stale", f"Diagnosis {diagnosis_id} no longer matches the run's failure")
        facts_at = time.time()
        worktree_paths = _task_worktree_paths(store, run_id)
        worktree_root = _resolve_worktree_root(cfg.daemon.worktree_root, repo)
        worktree_paths.extend(_milestone_worktree_paths(store, run_id, worktree_root))
        prompt = build_chat_prompt(
            facts, report, history, message, locale=locale,
            expression_style=expression_style or DEFAULT_EXPRESSION_STYLE,
            worktree_paths=worktree_paths, worktree_root=worktree_root, repo=repo,
        )
        run_dir = run_directory(repo, run_id)
        prompt_file = run_dir / "prompts" / f"{artifact_key}.md"

        def save_prompt() -> None:
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(prompt, encoding="utf-8")

        try:
            identity = _reserve(store, run_id, provider_name, model, artifact_key, "diagnosis_chat",
                                entry["failure_epoch"], save_prompt=save_prompt)
        except RunLimitPause as exc:
            _log_skipped(store, run_id, "limit_reached", "chat", failure_epoch(events), diagnosis_id=diagnosis_id)
            raise DiagnosisSkipped("limit_reached") from exc
        started = time.monotonic()
        receipt = None
        preparing = bool(identity) and dispatch is None
        error: BaseException | None = None
        try:
            if preparing:
                # dispatch_read_only returns only text. Capture the original receipt before parsing the reply.
                target, request, tool = _chat_request(provider, prompt)
                transport_model, _, effort = model.partition("@") if target.type == "http" else (model, "", "")
                with tempfile.TemporaryDirectory(prefix="vibebaton-chat-") as tmp:
                    workspace = Path(tmp) / "workspace"
                    workspace.mkdir()
                    preparing = False
                    receipt = asyncio.run(invoke_with_receipt(
                        cli_runner.invoke_provider, target, True, model=transport_model, effort=effort or None, prompt=request, cwd=workspace,
                        prompt_file=Path(tmp) / "prompt.md", output_file=Path(tmp) / "out.json",
                        credentials_path=credentials_path, pricing_settings=cfg.pricing,
                        default_stall_timeout=cfg.daemon.default_stall_timeout_sec,
                        default_hard_timeout=cfg.daemon.default_hard_timeout_sec, recover_startup_errors=True,
                    ))
                if receipt.status != "ok":
                    raise RuntimeError(f"{provider.name} returned {receipt.status}: {receipt.failure_excerpt(200)}")
                responding_model = model
                reply = _agy_markdown(receipt.text) if tool == "agy" else receipt.text
            else:
                options = dict(provider=provider, model=model, prompt=prompt, fallback=[], allow_workspace_write=False)
                if dispatch is None:
                    responding_model, reply = dispatch_read_only(cfg, credentials_path=credentials_path, **options)
                else:
                    responding_model, reply = dispatch(**options)
            if not isinstance(reply, str) or not reply.strip():
                raise RuntimeError("The model returned an empty reply.")
        except BaseException as exc:
            if not identity and not isinstance(exc, Exception):
                raise
            error = exc
        if receipt is None:
            kind = "template_error" if preparing else interruption_kind(error) if error else ""
            receipt = CLIResult("error" if error else "ok", 1 if error else 0, "", "",
                                round(time.monotonic() - started, 3), [], failure_kind=kind, **interrupted_cli_usage(error))
        elif error and receipt.status == "ok":
            receipt = replace(receipt, status="error", exit_code=1)
        _settle(store, run_id, provider, model, identity, receipt)
        if identity:
            asyncio.run(_phase_attention(store, cfg, run_id, credentials_path))
        if error is not None:
            if not isinstance(error, Exception):
                raise error
            raise DiagnosisError("provider_error", f"The model could not answer: {error}"[:500]) from error
        output_file = run_dir / "out" / f"{artifact_key}.json"
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(reply, encoding="utf-8")
        responding = f"{provider_name}:{responding_model}"
        now = time.time()
        chat_path = _diagnosis_dir(run_dir, diagnosis_id) / "chat.jsonl"
        pair = (
            {"role": "user", "content": message, "model": None, "at": now},
            {"role": "assistant", "content": reply, "model": responding, "at": now},
        )
        with chat_path.open("a+b") as stream:
            if stream.seek(0, 2):
                stream.seek(-1, 2)
                if stream.read(1) != b"\n":
                    stream.write(b"\n")  # Keep an interrupted last line separate from the new question.
            stream.write("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in pair).encode("utf-8"))
        store.log_event(
            run_id, CHAT_TURN, actor="human", message=f"Diagnosis chat turn {turn} on {diagnosis_id}",
            payload={"diagnosis_id": diagnosis_id, "turn": turn, "artifact_key": artifact_key},
        )
    return {"reply": reply, "turn": turn, "responding_model": responding, "facts_at": facts_at}
