"""SQLite WAL state machine, quota cooldown tracker, and telemetry event store."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, NamedTuple, NotRequired, TypedDict, cast, get_args

from .approval_policy import (
    ALLOWED_APPROVAL_GATES, ApprovalPolicy, derive_preset, normalize_gates, validate_idempotency_key,
)
from .config import BatonConfig
from .review_repair import (
    ApprovalBinding, ApprovalPurpose, Candidate, ExactGrant, MergeIntent, MergePath, ProgressFacts, prepare_merge, require_completion, require_progress, ValidationRound,
    Contract, NodeKey, NodeState, Pending, RepairRound, ScopeRequest, Review, ReviewDispatch, ReviewFailure, ReviewRequest, apply_review,
    TakeoverReason, apply_round, compatibility_projection, decode_state, queue_review, require_contract,
    CycleOpening, RecoveryView, RepairBudget, RetryScope, Usage, node_cycle, open_cycle, recovery_point, repair_trigger,
    candidate_ref, HandoffGroup, HandoffObligation, HandoffPlan, registered_dispatch, VoidCredential, RepairAttempt,
    REPAIR_CONTRACT,
)
from .schemas import PlanDAG, RunLimitPause, RunStatus, SchemaValidationError, TaskStatus, is_worktree_id
from . import review_separation as rs
from .unattended import (
    PhaseLimits, SNAPSHOT_EVENT, UnattendedSnapshot, check_offer, confirmation, inherit_snapshot,
    patch_lines, read_snapshot, root_snapshot,
)
from .unattended_meter import phase_state


def registered_candidates(state: NodeState) -> tuple[Candidate, ...]:
    """Every candidate a ledger names. Each keeps its ref until permanent release."""
    named = [state.candidate, *state.superseded_candidates]
    for item in state.rounds:
        named += [item.input_candidate, item.output_candidate]
    if state.merge_intent:
        named.append(state.merge_intent.candidate)
    return tuple(dict.fromkeys(c for c in named if c))


class ApprovalPolicySnapshot(NamedTuple):
    """An effective policy and the immutable event it came from."""

    policy: ApprovalPolicy
    event_id: int


class FailureSnapshot(NamedTuple):
    run: dict[str, Any]
    events: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    milestones: list[dict[str, Any]]
    reviews: dict[NodeKey, NodeState | None] | None


# plan_signoff is a launch option, not an approval gate, so it is not in ALLOWED_APPROVAL_GATES.
DecisionKind = Literal[
    "task_scope_amendment", "milestone_amendment", "milestone_signoff", "merge_conflict", "general", "plan_signoff",
]
DecisionSource = Literal["human", "policy_apply"]
DECISION_DETAIL_KEYS = ("provider", "login_cmd", "api_key_env", "command", "environment_error", "review_id", "call_id", "model")
_POLICY_DECISION_KINDS = frozenset(ALLOWED_APPROVAL_GATES) - {"final_merge"}


def _validate_policy_version(version: int | None) -> None:
    if version is not None and (type(version) is not int or version < 0):
        raise ValueError("expected_policy_version must be a nonnegative integer")


def _repair_paths_digest(data: Mapping[str, Any]) -> str:
    """Canonical digest of the engine-generated (issue_id, operation, path, reason) request."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class RunDecision(TypedDict):
    decision_id: str
    run_id: str
    decision_kind: DecisionKind
    milestone_id: str | None
    task_id: str | None
    candidate_sha: str | None
    policy_version: int
    status: Literal["open", "consumed", "auto_approved"]
    created_at: float
    consumed_at: float | None
    source: str


class DecisionState(TypedDict):
    run_status: str
    policy_version: int
    approval_policy: dict[str, object] | None
    open_decisions: list[RunDecision]


class ResolveDecisionResult(TypedDict):
    """Run status, open decision count, and launch eligibility at settlement."""

    run_status: str
    remaining_open_decisions: int
    should_start_daemon: bool
    launch_event_id: NotRequired[int]


class ResolveDaemonResult(NamedTuple):
    pid: int | None
    run_status: str
    error: str | None = None


_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 10000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    repo_path TEXT NOT NULL,
    rfc_path TEXT NOT NULL,
    plan_path TEXT,
    mode TEXT NOT NULL DEFAULT 'overnight',
    status TEXT NOT NULL,
    model_overrides_json TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '',
    human_prompt TEXT,
    human_decision TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL,
    archived_at REAL,
    archive_reason TEXT
);

CREATE TABLE IF NOT EXISTS milestones (
    run_id TEXT NOT NULL,
    id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    title TEXT NOT NULL,
    reviewer_role TEXT NOT NULL,
    gate_commands_json TEXT NOT NULL DEFAULT '[]',
    branch_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    review_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (run_id, id),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS run_review_separation (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    policy TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_waivers (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    review_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL UNIQUE,
    binding_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    run_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    id TEXT NOT NULL,
    title TEXT NOT NULL,
    tier TEXT NOT NULL,
    assignee_role TEXT NOT NULL,
    current_role TEXT NOT NULL,
    reviewer_role TEXT,
    spec_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    self_heal_count INTEGER NOT NULL DEFAULT 0,
    review_reject_count INTEGER NOT NULL DEFAULT 0,
    escalated INTEGER NOT NULL DEFAULT 0,
    worktree_path TEXT,
    branch_name TEXT,
    last_error TEXT,
    last_review_json TEXT,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (run_id, id),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS review_repair_state (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    node_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    PRIMARY KEY (run_id, node_kind, target_id)
);

CREATE TABLE IF NOT EXISTS review_repair_operations (
    run_id TEXT NOT NULL,
    node_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    applied INTEGER NOT NULL,
    PRIMARY KEY (run_id, node_kind, target_id, operation_id),
    FOREIGN KEY (run_id, node_kind, target_id)
        REFERENCES review_repair_state(run_id, node_kind, target_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS provider_quotas (
    provider TEXT PRIMARY KEY,
    cooldown_until REAL NOT NULL DEFAULT 0.0,
    backoff_step INTEGER NOT NULL DEFAULT 0,
    cooldown_hits INTEGER NOT NULL DEFAULT 0,
    last_reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    reset_at REAL NOT NULL DEFAULT 0.0,
    quota_kind TEXT NOT NULL DEFAULT '',
    rate_limit_summary TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    task_id TEXT,
    milestone_id TEXT,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'engine',
    message TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_events_run_kind ON events(run_id, kind, id);
CREATE INDEX IF NOT EXISTS idx_events_run_activity ON events(run_id, created_at, id)
    WHERE kind NOT IN ('run_archived', 'run_unarchived');
CREATE INDEX IF NOT EXISTS idx_milestones_running ON milestones(run_id) WHERE status = 'RUNNING';
CREATE INDEX IF NOT EXISTS idx_tasks_run_status ON tasks(run_id, status);
CREATE INDEX IF NOT EXISTS idx_runs_repo_created ON runs(repo_path, created_at);

CREATE TABLE IF NOT EXISTS run_execution_locks (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    token TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS phase_receipts (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    call_id TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    PRIMARY KEY (run_id, call_id)
);

CREATE TABLE IF NOT EXISTS diagnosis_dispatch_locks (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    call_id TEXT NOT NULL,
    token TEXT NOT NULL,
    PRIMARY KEY (run_id, call_id)
);

CREATE TABLE IF NOT EXISTS run_background_approvals (
    run_id TEXT PRIMARY KEY REFERENCES run_execution_locks(run_id) ON DELETE CASCADE,
    started_event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS run_stop_requests (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    had_executor INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS run_decisions (
    decision_id TEXT PRIMARY KEY NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    decision_kind TEXT NOT NULL,
    milestone_id TEXT,
    task_id TEXT,
    candidate_sha TEXT,
    policy_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'consumed', 'auto_approved')),
    created_at REAL NOT NULL,
    consumed_at REAL,
    source TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_run_decisions_open ON run_decisions(run_id, status);

CREATE TABLE IF NOT EXISTS run_resolve_idempotency (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    idempotency_key TEXT NOT NULL,
    response_json TEXT NOT NULL,
    PRIMARY KEY (run_id, idempotency_key)
);
"""

_SCHEMA_USER_VERSION = 2
_REQUIRED_SCHEMA_OBJECTS = frozenset({
    ("table", "runs"),
    ("table", "milestones"),
    ("table", "run_review_separation"),
    ("table", "review_waivers"),
    ("table", "tasks"),
    ("table", "review_repair_state"),
    ("table", "review_repair_operations"),
    ("table", "provider_quotas"),
    ("table", "events"),
    ("table", "run_execution_locks"),
    ("table", "phase_receipts"),
    ("table", "diagnosis_dispatch_locks"),
    ("table", "run_background_approvals"),
    ("table", "run_stop_requests"),
    ("table", "run_decisions"),
    ("table", "run_resolve_idempotency"),
    ("index", "idx_events_run"),
    ("index", "idx_events_run_kind"),
    ("index", "idx_events_run_activity"),
    ("index", "idx_milestones_running"),
    ("index", "idx_tasks_run_status"),
    ("index", "idx_runs_repo_created"),
    ("index", "idx_run_decisions_open"),
    ("index", "idx_runs_launch_request_id"),
    ("index", "idx_runs_parent"),
})

_LINEAGE_COLUMNS = ("parent_run_id", "base_ref", "start_sha", "result_sha", "launch_request_id")
_ACTIVE_RUN_STATUSES = (
    RunStatus.PENDING, RunStatus.PLANNING, RunStatus.RUNNING, RunStatus.PAUSED,
    RunStatus.WAITING_HUMAN, RunStatus.READY_FOR_FINAL_GATE,
)
_UNSET = object()
_VISIBILITY_EVENT_KINDS = ("run_archived", "run_unarchived")


def _parse_previous_updated_at(raw_payload: str | None) -> float:
    if not raw_payload:
        return 0.0
    try:
        loaded = json.loads(raw_payload)
    except (TypeError, ValueError, RecursionError):
        return 0.0
    if not isinstance(loaded, dict):
        return 0.0
    try:
        value = float(loaded.get("previous_updated_at") or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return value if value >= 0.0 and math.isfinite(value) else 0.0
_ARCHIVEABLE_RUN_STATUSES = (
    RunStatus.WAITING_HUMAN, RunStatus.PAUSED, RunStatus.READY_FOR_FINAL_GATE, RunStatus.FAILED,
)
_TERMINAL_RUN_STATUSES = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.SUPERSEDED)
_BUSY_TASK_STATUSES = (TaskStatus.RUNNING, TaskStatus.GATE_CHECKING, TaskStatus.REVIEWING, TaskStatus.COOLDOWN)
_UNTRACKED_EXECUTOR_GRACE_MS = 350


if sys.platform == "win32":
    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _KERNEL32.OpenProcess.restype = ctypes.c_void_p
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]
    _KERNEL32.CloseHandle.restype = ctypes.c_int
    _KERNEL32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    _KERNEL32.GetExitCodeProcess.restype = ctypes.c_int
    _KERNEL32.GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _KERNEL32.GetProcessTimes.restype = ctypes.c_int


def _win32_inspect_process(pid: int) -> tuple[bool, int]:
    """Return (is_alive, creation_ticks) for a local Windows PID."""
    if pid <= 0:
        return False, 0
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5
    handle = _KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED, 0
    try:
        creation, exit_t, kernel_t, user_t = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        ctime = 0
        if _KERNEL32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
        ):
            ctime = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
            if exit_t.dwHighDateTime or exit_t.dwLowDateTime:
                return False, ctime
        exit_code = ctypes.c_uint32(0)
        if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False, ctime
        return exit_code.value == STILL_ACTIVE, ctime
    finally:
        _KERNEL32.CloseHandle(handle)


def _get_process_creation_marker(pid: int) -> int:
    if pid <= 0:
        return 0
    if sys.platform == "win32":
        _, ctime = _win32_inspect_process(pid)
        return ctime
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 2:].split()
            if len(fields) >= 20 and fields[19].isdigit():
                return int(fields[19])
    except OSError:
        pass
    return 0


def _pid_is_alive(pid: int) -> bool:
    """Return whether a local OS process is currently alive."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        alive, _ = _win32_inspect_process(pid)
        return alive
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 2:].split()
            if fields and fields[0] == "Z":
                return False
    except OSError:
        pass
    return True


def _new_lock_token() -> str:
    pid = os.getpid()
    return f"pid:{pid}:{_get_process_creation_marker(pid)}:{uuid.uuid4().hex}"


def _is_lock_token_alive(token: str) -> bool:
    """Validate a lock token; synthetic non-pid tokens remain valid for unit tests."""
    if not token.startswith("pid:"):
        return True
    parts = token.split(":")
    if len(parts) < 3:
        return True
    try:
        pid = int(parts[1])
    except ValueError:
        return True
    if not _pid_is_alive(pid):
        return False
    if len(parts) >= 4 and parts[2].isdigit():
        recorded_ctime = int(parts[2])
        if recorded_ctime > 0:
            actual_ctime = _get_process_creation_marker(pid)
            if actual_ctime > 0 and actual_ctime != recorded_ctime:
                return False
    return True


def _untracked_grace_expired(had_executor: int) -> bool:
    return had_executor < -1 and int(time.time() * 1000) >= -had_executor


class RunTerminalError(ValueError):
    """A terminal run cannot be resumed or finalized."""

    def __init__(self, run_id: str, status: str) -> None:
        self.run_id, self.status = run_id, status
        super().__init__(f"Run {run_id} is {status} and cannot be resumed or finalized")


class ActiveRunError(ValueError):
    """A conflicting run, executor, or pending stop prevents this operation."""


class RunNotFailedError(ValueError):
    """A failed-run transition was requested after the run left FAILED."""


class RetriedTasks(list[str]):
    """The task IDs a retry reset or resolved, plus what it applied (``None`` for a plain retry)."""

    def __init__(self, task_ids: Sequence[str], *, applied: dict[str, Any] | None = None, replayed: bool = False) -> None:
        super().__init__(task_ids)
        self.applied = applied
        self.replayed = replayed
        self.resume_event_id: int | None = None
        self.retry_event_id: int | None = None


class DecisionConflictError(ValueError):
    """The request's decision or policy version no longer matches the run."""

    def __init__(self, message: str, latest_state: DecisionState) -> None:
        super().__init__(message)
        self.latest_state = latest_state


def resolve_plan_file(repo: Path, plan: Path) -> Path:
    """Prefer a repo-relative plan, retaining existing paths supplied relative to the caller."""
    candidate = repo / plan
    if not plan.is_absolute() and not candidate.exists() and plan.is_file():
        candidate = plan
    if not candidate.is_file():
        raise ValueError(f"Plan file missing or not a file: {candidate}")
    return candidate.resolve()


def run_directory(repo: Path, run_id: str) -> Path:
    if not is_worktree_id(run_id):
        raise ValueError(f"Invalid run ID: {run_id!r}")
    directory = repo.resolve() / ".baton" / "runs" / run_id
    if directory.resolve() != directory:
        raise ValueError("Run storage is redirected outside its designated directory")
    return directory


def _is_zero_test_gate_error(last_error: str) -> bool:
    if not last_error:
        return False
    lower = last_error.lower()
    if "no tests ran" in lower or "ran 0 tests" in lower:
        return True
    return "exit=5" in lower and ("0 tests" in lower or "no test" in lower)


def _path_matches_allowed(changed_path: str, allowed_entry: str) -> bool:
    norm_changed = changed_path.replace("\\", "/").strip("/")
    norm_allowed = allowed_entry.replace("\\", "/").strip("/")
    if not norm_changed or not norm_allowed:
        return False
    return norm_changed == norm_allowed or norm_changed.startswith(norm_allowed + "/")


def _should_rerun_after_handoff(task_row: Mapping[str, Any], changed_files: Sequence[str] | None) -> bool:
    """Return whether a failed task should re-run instead of being marked PASSED on handoff return."""
    last_error = str(task_row["last_error"] or "")
    if not _is_zero_test_gate_error(last_error):
        return False
    raw_spec = task_row["spec_json"]
    allowed_paths: list[str] = []
    if isinstance(raw_spec, str) and raw_spec.strip():
        try:
            spec_data = json.loads(raw_spec)
        except ValueError:
            spec_data = {}
        if isinstance(spec_data, dict) and isinstance(spec_data.get("allowed_paths"), list):
            allowed_paths = [str(p) for p in spec_data["allowed_paths"] if isinstance(p, str) and p.strip()]
    if not allowed_paths or changed_files is None:
        return False
    return not any(
        _path_matches_allowed(changed, allowed)
        for changed in changed_files
        for allowed in allowed_paths
    )


_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")


def _plan_handoff(
    run_id: str, milestone_id: str, baseline_sha: str, handoff_sha: str, tasks: Sequence[Mapping[str, Any]],
    events: list[dict[str, Any]], states: Mapping[str, NodeState | None], changed_files: Sequence[str] | None,
    rerun_failed_tasks: bool | None, *, operations: Mapping[str, str] | None = None,
    grants: Mapping[str, tuple[ExactGrant, ...]] | None = None,
    deliveries: Mapping[str, tuple[str, ...]] | None = None,
    initial_deliveries: Mapping[str, tuple[str, ...]] | None = None,
    milestone_state: NodeState | None = None, milestone_grants: tuple[ExactGrant, ...] = (),
) -> tuple[HandoffPlan, dict[str, Any]]:
    """Split a repair_contract=1 handoff into reimplement, verify-only and untouched failed tasks.

    A change belongs to every task whose effective scope or open issue names it, so a shared file
    is verified once per task. A change no task of the milestone may own stops the handoff.
    """
    from . import diagnosis, git_ops  # diagnosis imports this module

    changed = tuple(dict.fromkeys(p.replace("\\", "/") for p in changed_files or ()))
    if not changed:
        raise diagnosis.DiagnosisError("handoff_paths_unknown", "The handed-back commit has no readable changed paths.")
    # Authorization and impact are separate. An issue or dependency adds verification,
    # never write permission. Empty legacy scopes cover only proven delivery paths.
    owned: set[str] = set()
    impacts: dict[str, set[str]] = {}
    specs = {task["id"]: json.loads(task["spec_json"] or "{}") for task in tasks}
    for tid, spec in specs.items():
        allowed = diagnosis.effective_allowed_paths(spec.get("allowed_paths") or [], events, tid)
        state = states.get(tid)
        prior = set((deliveries or {}).get(tid, ()))
        # The whole delta needs review, but a grant cannot turn a repair-only file into general scope.
        original = (initial_deliveries or {}).get(tid)
        fallback = prior if original is None else prior.intersection(original)
        exact = {
            g.path for g in (grants or {}).get(tid, ()) if state and g.node == NodeKey(run_id, "task", tid)
            and g.cycle == state.cycle and g.operation == (operations or {}).get(g.path)
            and g.issue_id in {i.id for i in state.unresolved}
        }
        permitted = {p for p in changed if p in exact or (p in fallback if not allowed else
                     p in allowed or git_ops._matches_any_glob(p, allowed))}
        owned.update(permitted)
        relevant = {p for i in state.unresolved for p in
                    (i.finding.file, *(a.path for a in i.finding.related_paths))} if state else set()
        impacts[tid] = permitted | set(changed).intersection(prior | relevant)
    for _ in range(len(specs)):
        if not any(impacts.values()):
            break
        previous = {tid: paths.copy() for tid, paths in impacts.items()}
        for tid, spec in specs.items():
            for dep in spec.get("depends_on") or []:
                impacts[tid].update(previous.get(dep, ()))
        if previous == impacts:
            break
    hits = {tid: tuple(p for p in changed if p in paths) for tid, paths in impacts.items()}
    integration = []
    if milestone_state and milestone_state.node == NodeKey(run_id, "milestone", milestone_id):
        unresolved = {i.id for i in milestone_state.unresolved}
        for grant in milestone_grants:
            if (grant.node == milestone_state.node and grant.cycle == milestone_state.cycle
                    and grant.issue_id in unresolved and grant.path in changed
                    and grant.operation == (operations or {}).get(grant.path)):
                owned.add(grant.path)
                integration.append(dict(path=grant.path, issue_id=grant.issue_id, operation=grant.operation))
    unattributed = [p for p in changed if p not in owned]
    if unattributed:
        raise diagnosis.DiagnosisError(
            "handoff_unattributed",
            f"No task of {milestone_id} may own these handed-back changes: {', '.join(unattributed)}")

    obligations: list[HandoffObligation] = []
    for task in tasks:
        if task["status"] != TaskStatus.FAILED.value:
            continue
        task_id, paths = task["id"], hits[task["id"]]
        if rerun_failed_tasks is True or (
                rerun_failed_tasks is None and not paths and _should_rerun_after_handoff(task, changed)):
            group = HandoffGroup.RERUN
        else:
            group = HandoffGroup.VERIFY if paths else HandoffGroup.UNTOUCHED
        state = states.get(task_id)
        obligations.append(HandoffObligation(
            NodeKey(run_id, "task", task_id), group, paths if group != HandoffGroup.UNTOUCHED else (),
            tuple(issue.id for issue in state.unresolved) if state else ()))
    plan = HandoffPlan(run_id, milestone_id, baseline_sha, handoff_sha, tuple(obligations))
    if obligations and not plan.outstanding:
        raise diagnosis.DiagnosisError(
            "handoff_no_target",
            f"The handed-back changes touch none of the failed tasks of {milestone_id}. "
            "Choose rerun_failed_tasks=true to reimplement them.")
    groups = {g: [o.node.target_id for o in obligations if o.group == g] for g in HandoffGroup}
    record = {
        "baseline_sha": baseline_sha, "handoff_sha": handoff_sha, "changed_paths": list(changed),
        "operations": dict(operations or {}), "affected_paths": {k: list(v) for k, v in hits.items() if v},
        "integration": integration,
        "obligations": [{"task_id": o.node.target_id, "group": o.group.value, "paths": list(o.paths),
                         "issue_ids": list(o.issue_ids),
                         "test_only": bool(o.paths) and all(_TEST_PATH.search(p) for p in o.paths)}
                        for o in obligations],
        "rerun_task_ids": groups[HandoffGroup.RERUN], "verify_task_ids": groups[HandoffGroup.VERIFY],
        "untouched_task_ids": groups[HandoffGroup.UNTOUCHED],
        # Already passed work the commit changed. The milestone review must recheck its clauses.
        "affected_passed_task_ids": [t["id"] for t in tasks
                                     if t["status"] == TaskStatus.PASSED.value and hits[t["id"]]],
    }
    return plan, record


def handoff_reviews(events: Sequence[Mapping[str, Any]], mid: str) -> list[dict[str, Any]]:
    """Freeze each affected task as an independent review obligation, including earlier deliveries."""
    checks = []
    for event in events:
        if event["kind"] != "manual_handoff_returned" or event["milestone_id"] != mid:
            continue
        record = json.loads(event["payload_json"]).get("handoff_plan")
        if not record:
            continue
        obligations = [o for o in record["obligations"] if o["group"] != HandoffGroup.UNTOUCHED]
        obligations.extend(dict(task_id=tid, group="previously_passed", paths=record["affected_paths"][tid])
                           for tid in record["affected_passed_task_ids"])
        if record.get("integration"):
            rows = record["integration"]
            checks.append(dict(id=f"handoff/{event['id']}/milestone/{mid}", group="integration",
                               issue_ids=sorted({r["issue_id"] for r in rows}),
                               paths=sorted({r["path"] for r in rows}), operations=rows,
                               baseline_sha=record["baseline_sha"], handoff_sha=record["handoff_sha"]))
        for task in obligations:
            checks.append(dict(**task, id=f"handoff/{event['id']}/{task['task_id']}",
                               baseline_sha=record["baseline_sha"], handoff_sha=record["handoff_sha"]))
    return checks


def handoff_verification(events: Sequence[Mapping[str, Any]], task_id: str) -> dict[str, Any] | None:
    task = handoff_task(events, task_id)
    return task if task and task["group"] == HandoffGroup.VERIFY else None


def handoff_task(events: Sequence[Mapping[str, Any]], task_id: str) -> dict[str, Any] | None:
    """Return this task's exact commit and next step for the active handoff cycle."""
    from . import diagnosis  # diagnosis imports this module

    retry_id, retry = diagnosis.node_retry(events, "task", task_id)
    if (retry.get("mode") != "handoff" or "verify_task_ids" not in retry or task_id not in
            [*(retry.get("verify_task_ids") or []), *(retry.get("rerun_task_ids") or [])]):
        return None
    returned = next((e for e in reversed(events) if e["id"] < retry_id and e["kind"] == "manual_handoff_returned"
                     and json.loads(e["payload_json"]).get("handoff_sha") == retry.get("handoff_sha")), None)
    record = json.loads(returned["payload_json"]).get("handoff_plan") if returned else None
    if not isinstance(record, dict) or record.get("handoff_sha") != retry.get("handoff_sha"):
        raise SchemaValidationError("Handoff plan missing for a verify-only task")
    matches = [o for o in record["obligations"] if o["task_id"] == task_id]
    expected = HandoffGroup.VERIFY if task_id in retry["verify_task_ids"] else HandoffGroup.RERUN
    if (len(matches) != 1 or matches[0]["group"] != expected
            or record.get("baseline_sha") != retry.get("baseline_sha")):
        raise SchemaValidationError("Changed handoff obligation")
    obligation = matches[0]
    return {**obligation, "milestone_id": returned["milestone_id"], "baseline_sha": record["baseline_sha"],
            "handoff_sha": record["handoff_sha"], "retry_event_id": retry_id}


@dataclass
class _RunRequest:
    """A single CLI or MCP request can queue behind a writer during schema initialization."""
    run_id: str
    event_id: int | None = None


def _latest_event_id(conn: sqlite3.Connection, run_id: str) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]


class StateStore:
    """Cross-process safe SQLite WAL store shared by MCP Server and background Daemon."""

    def __init__(self, db_path: Path, *, workspace: Path | None = None, _request: _RunRequest | None = None) -> None:
        self.db_path = db_path.resolve()
        self.workspace = str(workspace.resolve()) if workspace is not None else None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema(_request)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _write_transaction(self, *, reap: bool = False) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._publish_receipts(conn)
            if reap:
                self._reap_stale_locks_in_conn(conn)
            yield conn

    def _init_schema(self, request: _RunRequest | None = None) -> None:
        with self._connect() as conn:
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            if user_version == _SCHEMA_USER_VERSION and request is None:
                existing = {
                    (row[0], row[1])
                    for row in conn.execute(
                        "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')"
                    ).fetchall()
                }
                if _REQUIRED_SCHEMA_OBJECTS.issubset(existing):
                    if self.workspace is None:
                        has_receipts = (
                            conn.execute("SELECT 1 FROM phase_receipts LIMIT 1").fetchone() is not None
                        )
                    else:
                        has_receipts = (
                            conn.execute(
                                "SELECT 1 FROM phase_receipts p "
                                "WHERE EXISTS (SELECT 1 FROM runs r WHERE r.id = p.run_id AND r.repo_path = ?) "
                                "LIMIT 1",
                                (self.workspace,),
                            ).fetchone()
                            is not None
                        )
                    needs_reconcile = has_receipts or (
                        conn.execute(
                            "SELECT 1 FROM milestones m WHERE m.status='RUNNING' "
                            "AND EXISTS (SELECT 1 FROM runs r WHERE r.id = m.run_id AND r.status='FAILED') "
                            "AND NOT EXISTS ("
                            "SELECT 1 FROM review_repair_state s WHERE s.run_id = m.run_id "
                            "AND s.node_kind='milestone' AND s.target_id = m.id "
                            "AND json_extract(s.state_json, '$.merge_intent') IS NOT NULL"
                            ") LIMIT 1"
                        ).fetchone()
                        is not None
                    )
                    if needs_reconcile:
                        conn.execute("BEGIN IMMEDIATE")
                        self._fail_running_milestones(conn)
                        self._publish_receipts(conn)
                    return

            # Switching a legacy database to WAL can return SQLITE_BUSY without
            # honoring busy_timeout when another opener is switching it too.
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    if request is not None and request.event_id is None:
                        has_events = conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
                        ).fetchone()
                        request.event_id = _latest_event_id(conn, request.run_id) if has_events else 0
                    conn.executescript(_SCHEMA_SQL)
                    break
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                    if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            # Serialize the check and ALTERs across store instances. SQLite's
            # executescript commits first, so start a transaction afterwards.
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
            for column in (*_LINEAGE_COLUMNS, "rfc_snapshot_path", "archive_reason"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {column} TEXT")
            if "archived_at" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN archived_at REAL")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_launch_request_id "
                "ON runs(launch_request_id) WHERE launch_request_id IS NOT NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_parent "
                "ON runs(parent_run_id) WHERE parent_run_id IS NOT NULL"
            )
            quota_columns = {row["name"] for row in conn.execute("PRAGMA table_info(provider_quotas)")}
            for col_name, col_def in (
                ("reset_at", "REAL NOT NULL DEFAULT 0.0"),
                ("quota_kind", "TEXT NOT NULL DEFAULT ''"),
                ("rate_limit_summary", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in quota_columns:
                    conn.execute(f"ALTER TABLE provider_quotas ADD COLUMN {col_name} {col_def}")
            conn.execute(f"PRAGMA user_version = {_SCHEMA_USER_VERSION}")

            self._fail_running_milestones(conn)
            self._publish_receipts(conn)

    @staticmethod
    def _fail_running_milestones(conn: sqlite3.Connection) -> None:
        """A retry, a takeover and a repair look for the failed milestone of a failed run.

        One with a recorded merge stays as it is. A plain retry settles that merge, a new cycle could not.
        """
        conn.execute(
            "UPDATE milestones SET status='FAILED' "
            "WHERE (status='RUNNING' OR (status='WAITING_HUMAN' "
            "AND NOT EXISTS (SELECT 1 FROM run_decisions WHERE run_id=milestones.run_id AND status='open' "
            "AND (milestone_id=milestones.id OR milestone_id IS NULL)) "
            "AND (run_id, id) NOT IN (SELECT run_id, target_id FROM review_repair_state "
            "WHERE node_kind='milestone' AND json_extract(state_json, '$.pending.kind')='review_wait'))) "
            "AND run_id IN (SELECT id FROM runs WHERE status='FAILED') "
            "AND (run_id, id) NOT IN (SELECT run_id, target_id FROM review_repair_state "
            "WHERE node_kind='milestone' AND json_extract(state_json, '$.merge_intent') IS NOT NULL)"
        )

    def _publish_receipts(self, conn: sqlite3.Connection) -> None:
        """Publish each saved result, its limit decision and any diagnosis unlock atomically."""
        for row in conn.execute("SELECT rowid,* FROM phase_receipts ORDER BY rowid").fetchall():
            rid = row["run_id"]
            if self.workspace and not self._find_run_row(conn, rid):
                continue
            self._log_event_in_conn(conn, rid, "role_completed", **json.loads(row["fields_json"]))
            self._settle_phase(conn, rid)
            conn.execute("DELETE FROM phase_receipts WHERE rowid=?", (row["rowid"],))

    @staticmethod
    def _repair_contract(conn: sqlite3.Connection, run_id: str) -> Contract:
        event = conn.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='run_created' ORDER BY id LIMIT 1",
            (run_id,),
        ).fetchone()
        has_state = conn.execute("SELECT 1 FROM review_repair_state WHERE run_id=? LIMIT 1",
                                 (run_id,)).fetchone() is not None
        return require_contract(json.loads(event[0]) if event else {}, has_state=has_state)

    @staticmethod
    def _repair_state(conn: sqlite3.Connection, node: NodeKey) -> NodeState | None:
        row = conn.execute(
            "SELECT revision,state_json FROM review_repair_state WHERE run_id=? AND node_kind=? AND target_id=?",
            (node.run_id, node.node_kind, node.target_id),
        ).fetchone()
        if row is None:
            return None
        state = decode_state(row["state_json"])
        if state.node != node or state.revision != row["revision"]:
            raise SchemaValidationError("Inconsistent repair state")
        return state

    @staticmethod
    def _cycle_superseded(conn: sqlite3.Connection, candidate: Candidate) -> bool:
        """The accepted retry revokes the old input in the same transaction, before Git checkout.

        Keep the old ledger for exact recovery. Only a CycleOpening backed by this node's
        latest event can replace it. An interrupted retry or a sibling retry has no effect.
        """
        rows = conn.execute(
            "SELECT id, run_id, kind, payload_json FROM events WHERE run_id=? AND id>? "
            "AND kind='failure_retried' ORDER BY id", (candidate.node.run_id, candidate.cycle))
        return bool(node_cycle((dict(row) for row in rows), candidate.node))

    def repair_contract(self, run_id: str) -> Contract:
        with self._connect() as conn:
            conn.execute("BEGIN")
            return self._repair_contract(conn, run_id)

    @staticmethod
    def _dispatch_limits(conn: sqlite3.Connection, rid: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Check dispatch eligibility under the writer lock and return the same event snapshot."""
        from .report import compute_run_limit_state

        if (conn.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()[0]
                not in (RunStatus.PENDING, RunStatus.PLANNING, RunStatus.RUNNING)
                or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id=?", (rid,)).fetchone()):
            raise RunLimitPause()
        events = [dict(row) for row in conn.execute(
            "SELECT id,kind,payload_json,created_at FROM events WHERE run_id=? ORDER BY id", (rid,)
        )]
        limits = compute_run_limit_state(events)
        if limits.get("hits"):
            raise RunLimitPause()
        return events, limits["reached"]

    @staticmethod
    def _waiver_binding(state: NodeState, purpose: str) -> rs.WaiverBinding:
        return rs.WaiverBinding(run_id=state.node.run_id, node_id=state.node.target_id,
                                candidate_sha=state.candidate.candidate_sha,
                                round=len(state.rounds), purpose=purpose)

    def review_waiver(self, request: ReviewRequest, purpose: str) -> bool:
        node = request.candidate.node
        with self._connect() as conn:
            row = conn.execute("SELECT binding_json FROM review_waivers WHERE run_id=? AND review_id=?",
                               (node.run_id, request.review_id)).fetchone()
            if not row:
                return False
            state = self._repair_state(conn, node)
            if (state and state.pending == Pending("review", request)
                    and rs.waiver_matches(json.loads(row[0]), self._waiver_binding(state, purpose))):
                return True
            conn.execute("DELETE FROM review_waivers WHERE run_id=? AND review_id=?",
                         (node.run_id, request.review_id))
            return False

    @staticmethod
    def _query_events_by_kinds(
        conn: sqlite3.Connection,
        run_id: str,
        kinds: Sequence[str],
        *,
        columns: str = "*",
        extra_where: str = "",
        extra_params: Sequence[Any] = (),
        order: Literal["ASC", "DESC"] | None = "ASC",
        limit: int | None = None,
    ) -> sqlite3.Cursor:
        """Query events for one run across multiple kinds via UNION ALL on idx_events_run_kind."""
        unique_kinds = tuple(dict.fromkeys(str(k) for k in kinds))
        if not unique_kinds:
            return conn.execute("SELECT 1 WHERE 0")
        where = f"run_id = ? AND kind = ?{f' AND ({extra_where})' if extra_where else ''}"
        select_cols = columns
        if len(unique_kinds) > 1 and order is not None and columns != "*":
            col_names = {c.strip().split()[-1].split(".")[-1] for c in columns.split(",")}
            if "id" not in col_names:
                select_cols = f"{columns}, id"
        tail = f" ORDER BY id {order}" if order is not None else ""
        if limit is not None:
            tail += " LIMIT ?"
        if len(unique_kinds) == 1:
            sql = f"SELECT {select_cols} FROM events WHERE {where}{tail}"
            params: list[Any] = [run_id, unique_kinds[0], *extra_params]
        else:
            branches = " UNION ALL ".join(
                f"SELECT {select_cols} FROM events WHERE {where}" for _ in unique_kinds
            )
            sql = f"{branches}{tail}"
            params = []
            for kind in unique_kinds:
                params.extend((run_id, kind, *extra_params))
        if limit is not None:
            params.append(limit)
        return conn.execute(sql, params)

    def audit_review_waivers(self, run_id: str) -> None:
        from .unattended_audit import audit_review_separation

        with self._connect() as conn:
            rows = self._query_events_by_kinds(conn, run_id, ("human_decision", "review_separation_waived"))
            events = [dict(row) for row in rows]
        if any(e["kind"] == "review_separation_waived" for e in events):
            passed = audit_review_separation(events)
            self.log_event(run_id, "review_separation_audited",
                           payload={"passed": passed, "checks": {"review_separation": passed}})

    @contextmanager
    def review_dispatch(
        self, request: ReviewRequest, *, actor: str, message: str, task_id: str | None,
        milestone_id: str | None, payload: dict[str, Any], expected_attempts: int,
        waived_model: str | None = None,
    ) -> Iterator[int | None]:
        """Reserve one metered invocation. Only prepare files inside this transaction.

        None means a hard limit was reached. A failed file reservation rolls back.
        The caller supplies artifact_key in payload before exiting the context.
        """
        node = request.candidate.node
        rid = node.run_id
        with self._write_transaction() as conn:
            if self._repair_contract(conn, rid) != Contract.V1:
                raise SchemaValidationError("Review dispatch requires repair_contract=1")
            state = self._repair_state(conn, node)
            if (not state or state.candidate != request.candidate or not state.pending
                    or self._cycle_superseded(conn, state.candidate)
                    or state.pending.kind != "review" or state.pending.request != request):
                raise SchemaValidationError("Stale review request")
            events, reached = self._dispatch_limits(conn, rid)
            if reached is not None:
                yield None
                return
            binding = dict(node_kind=node.node_kind, target_id=node.target_id, cycle=state.cycle,
                           candidate_id=state.candidate.candidate_id, review_id=request.review_id,
                           review_kind=request.review_kind, correction=request.correction)
            if not all(isinstance(payload.get(k), str) and re.fullmatch("[0-9a-f]{64}", payload[k])
                       for k in ("context_hash", "template_sha256")):
                raise SchemaValidationError("Missing review context binding")
            attempt = 1
            outstanding = set()
            for event in events:
                if event["kind"] not in ("role_invoked", "role_completed"):
                    continue
                previous = json.loads(event["payload_json"])
                if any(previous.get(k) != v for k, v in binding.items() if k != "correction"):
                    continue
                if any(
                    previous.get(field) != payload.get(field) for field in ("context_hash", "template_sha256", "lineup", "role")
                ):
                    raise SchemaValidationError("Review context changed")
                if previous.get("correction") != request.correction:
                    continue
                if event["kind"] == "role_invoked":
                    attempt += 1
                    outstanding.add(previous["call_id"])
                elif previous.get("status") in ("error", "timeout", "stalled", "auth_failed", "rate_limited"):
                    outstanding.discard(previous["call_id"])
            if outstanding:
                raise SchemaValidationError("Review already dispatched or awaiting result processing")
            if attempt != expected_attempts + 1:
                raise SchemaValidationError("Stale review attempt history")
            # Any first invocation retires the grant, including an independent replacement.
            grant = conn.execute("DELETE FROM review_waivers WHERE run_id=? AND review_id=? "
                                 "RETURNING decision_id,binding_json", (rid, request.review_id)).fetchone()
            if waived_model is not None:
                current = self._waiver_binding(state, payload["purpose"])
                if not grant or not rs.waiver_matches(json.loads(grant[1]), current):
                    raise SchemaValidationError("Missing or stale review waiver")
                self._log_event_in_conn(conn, rid, "review_separation_waived", actor="human",
                                        task_id=task_id, milestone_id=milestone_id,
                                        payload=dict(current, decision_id=grant[0], actor="human",
                                                     review_id=request.review_id, model_key=waived_model))
            payload.update(binding, attempt=attempt, candidate_sha=state.candidate.candidate_sha,
                           tree_sha=state.candidate.tree_sha, base_sha=state.candidate.base_sha)
            yield attempt
            self._log_event_in_conn(conn, rid, "role_invoked", actor=actor, message=message,
                                    task_id=task_id, milestone_id=milestone_id, payload=payload)

    def read_recovery(self, node: NodeKey) -> RecoveryView:
        """One consistent read of the node cycle, ledger, resume point and budget readings.

        Read-only for every contract version. Unknown or inconsistent versions raise.
        """
        from .report import compute_run_limit_state

        with self._connect() as conn:
            conn.execute("BEGIN")
            if not conn.execute("SELECT 1 FROM runs WHERE id=?", (node.run_id,)).fetchone():
                raise ValueError(f"Run '{node.run_id}' not found")
            contract = self._repair_contract(conn, node.run_id)
            state = self._repair_state(conn, node)
            events = [dict(row) for row in conn.execute(
                "SELECT id,run_id,kind,payload_json,created_at FROM events WHERE run_id=? ORDER BY id", (node.run_id,),
            )]
        period = compute_run_limit_state(events)
        usage = period["usage"]
        if "hits" in period:
            # v1 修复预算即使没有费用报告也使用数值合计。
            cumulative = usage = dict(usage, reported_cost_usd=usage["reported_cost_usd"] or 0.0)
        else:
            cumulative = compute_run_limit_state(
                [e for e in events if e["kind"] not in ("limit_reached", "limits_in_force")])["usage"]
        cycle = node_cycle(events, node)
        current = state if state and state.cycle == cycle else None
        budget = RepairBudget(
            Usage.from_usage(cumulative), Usage.from_usage(usage), period["baseline_event_id"],
            cycle, current.valid_rejects if current else 0, current.repairs_used if current else 0,
            state.repair_limit if state else None,
        )
        return RecoveryView(node, contract, cycle, state, recovery_point(state), budget)

    def pending_task_merge(self, node: NodeKey) -> NodeState | None:
        """Ordinary tasks without a review persist their only merge intent in the event stream."""
        with self._connect() as conn:
            row = self._query_events_by_kinds(
                conn, node.run_id, ("task_merge_prepared", "task_passed"),
                columns="kind, payload_json", extra_where="task_id = ?", extra_params=(node.target_id,),
                order="DESC", limit=1,
            ).fetchone()
            if not row or row["kind"] != "task_merge_prepared":
                return None
            prepared = decode_state(row["payload_json"])
            if (prepared.node != node or prepared.review_required or not prepared.merge_intent
                    or prepared.merge_intent.path != MergePath.TASK
                    or prepared.merge_intent.candidate != prepared.candidate):
                raise SchemaValidationError("Invalid pending task merge")
            return prepared

    def get_repair_state(self, node: NodeKey) -> NodeState | None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            self._repair_contract(conn, node.run_id)
            return self._repair_state(conn, node)

    @staticmethod
    def _list_repair_states_in_conn(conn: sqlite3.Connection, run_id: str) -> dict[tuple[str, str], NodeState]:
        rows = conn.execute(
            "SELECT node_kind,target_id,revision,state_json FROM review_repair_state WHERE run_id=?",
            (run_id,),
        ).fetchall()
        states: dict[tuple[str, str], NodeState] = {}
        for row in rows:
            node = NodeKey(run_id, row["node_kind"], row["target_id"])
            state = decode_state(row["state_json"])
            if state.node != node or state.revision != row["revision"]:
                raise SchemaValidationError("Inconsistent repair state")
            states[(row["node_kind"], row["target_id"])] = state
        return states

    def list_repair_states(self, run_id: str) -> dict[tuple[str, str], NodeState]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            self._repair_contract(conn, run_id)
            return self._list_repair_states_in_conn(conn, run_id)

    def freeze_repair_authorization(self, run_id: str, plans: dict[str, Any]) -> dict[str, Any]:
        """Concurrent first readers must all use the same server-computed authorization."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._repair_contract(conn, run_id) != Contract.V1:
                raise SchemaValidationError("Repair authorization requires repair_contract=1")
            row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='repair_authorization' "
                               "ORDER BY id LIMIT 1", (run_id,)).fetchone()
            if row:
                return json.loads(row[0])
            self._log_event_in_conn(conn, run_id, "repair_authorization", payload=plans)
            return plans

    def register_repair_call(
        self, state: NodeState, item: RepairRound | None, *, last_event: int, payload: dict[str, Any],
        task_id: str | None, milestone_id: str | None,
    ) -> bool:
        """Reserve one invocation and (only on attempt one) its round under the same writer lock."""
        node = state.node
        rid = node.run_id
        with self._write_transaction() as conn:
            if (self._repair_contract(conn, rid) != Contract.V1 or self._repair_state(conn, node) != state
                    or self._cycle_superseded(conn, state.candidate)):
                raise SchemaValidationError("Stale repair dispatch")
            events, reached = self._dispatch_limits(conn, rid)
            if reached:
                raise RunLimitPause()
            if any(e["id"] > last_event and e["kind"] in ("failure_retried", "node_model_updated")
                   for e in events):
                return False
            # A quota change need not emit a run event. Check it under the same
            # writer lock as the call, the attempt and the optional round charge.
            if node.node_kind == "milestone" and conn.execute(
                "SELECT 1 FROM provider_quotas WHERE provider=? AND "
                "(quota_kind='billing_exhausted' OR cooldown_until>?)",
                (payload["provider"], time.time()),
            ).fetchone():
                return False
            if item is None:
                # Round zero integrates existing deferrals. The call is metered, the repair budget is not.
                if (node.node_kind != "milestone" or state.current_rounds or state.pending or state.current_reviews
                        or node.target_id != milestone_id or task_id or payload.get("round") != 0
                        or payload.get("purpose") != "milestone_repair"
                        or payload.get("decision_kind") != "deferral"
                        or not self._open_scope_deferrals_in_conn(conn, rid, milestone_id)):
                    raise SchemaValidationError("Invalid uncharged scope integration")
            elif payload["attempt"] == 1:
                amendment = bool(state.pending and state.pending.kind == "amendment")
                if node.node_kind == "milestone" and amendment != (payload.get("decision_kind") == "milestone_amendment"):
                    raise SchemaValidationError("Wrong milestone repair purpose")
                if node.node_kind == "milestone" and amendment:
                    if (not state.approval or state.approval.purpose != ApprovalPurpose.SCOPE
                            or not self.read_approval(state.approval)):
                        raise SchemaValidationError("Missing milestone amendment approval")
                    if read_snapshot(conn, rid):
                        payload["scope_decision_id"] = state.approval.decision_id
                    state = replace(state, pending=None, approval=None)
                    conn.execute("UPDATE review_repair_state SET state_json=? WHERE run_id=? AND node_kind=? AND target_id=?",
                                 (json.dumps(asdict(state)), rid, node.node_kind, node.target_id))
                registered = self.commit_repair(
                    node, item, operation_id=payload["call_id"], expected_revision=state.revision,
                    request_id=item.trigger_review_id, _conn=conn,
                )
                if not registered or registered.rounds[-1] != item:
                    raise SchemaValidationError("Stale repair registration")
                if node.node_kind == "milestone":
                    self._log_event_in_conn(conn, rid, "milestone_fix_round", milestone_id=milestone_id,
                                            payload={"round": registered.repairs_used, "call_id": payload["call_id"],
                                                     "decision_kind": payload.get("decision_kind", "review")})
            elif not state.rounds or state.rounds[-1] != item:
                raise SchemaValidationError("Missing active repair round")
            elif payload.get("self_heal"):
                if item.output_candidate or item.billing_status != "charged":
                    raise SchemaValidationError("Closed repair round")
                if node.node_kind == "task":
                    updated = conn.execute(
                        "UPDATE tasks SET self_heal_count=self_heal_count+1 "
                        "WHERE run_id=? AND id=? AND self_heal_count<?", (rid, node.target_id, payload["heal_limit"]))
                    if updated.rowcount != 1:
                        raise SchemaValidationError("Task self-heal budget exhausted")
                else:
                    if state.repairs_used >= state.repair_limit:
                        raise SchemaValidationError("Milestone repair budget exhausted")
                    billed = replace(state, repairs_used=state.repairs_used + 1, revision=state.revision + 1)
                    conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                                 "WHERE run_id=? AND node_kind=? AND target_id=?",
                                 (billed.revision, json.dumps(asdict(billed), ensure_ascii=False),
                                  rid, node.node_kind, node.target_id))
                    self._log_event_in_conn(conn, rid, "milestone_fix_round", milestone_id=milestone_id,
                                            payload={"round": billed.repairs_used, "call_id": payload["call_id"]})
            self._log_event_in_conn(
                conn, rid, "role_invoked", actor=f"{payload['role']}:{payload['model']}",
                task_id=task_id, milestone_id=milestone_id, payload=payload,
                message=f"Invoking {payload['role']} ({payload['provider']}/{payload['model']})",
            )
            return True

    @staticmethod
    def _task_void_credential(conn: sqlite3.Connection, state: NodeState) -> VoidCredential | None:
        """Bind a refund to the registered task call. A fallback that ran or is unknown vetoes it."""
        from .report import unstarted_call

        item = registered_dispatch(state)
        node = state.node
        if not item or node.node_kind != "task":
            return None
        binding = dict(node_kind="task", target_id=node.target_id, cycle=state.cycle,
                       round=item.round, candidate_id=item.input_candidate.candidate_id)
        first = None
        calls, done = {}, {}
        for row in StateStore._query_events_by_kinds(
            conn, node.run_id, ("repair_round_registered", "role_invoked", "role_completed"),
            columns="kind, payload_json", extra_where="task_id = ?", extra_params=(node.target_id,),
        ):
            data = json.loads(row["payload_json"])
            if any(data.get(k) != v for k, v in binding.items()):
                continue
            if row["kind"] == "repair_round_registered":
                if first:
                    return None
                first = data.get("operation_id")
                continue
            if data.get("purpose") != "task_repair":
                continue
            key = data.get("call_id")
            if not key or not first or data.get("self_heal") or data.get("review_id") != item.trigger_review_id:
                return None
            if row["kind"] == "role_invoked":
                if key in calls or data.get("attempt") != len(calls) + 1:
                    return None
                calls[key] = data
            elif (key not in calls or key in done or not unstarted_call(calls[key], data, allow_auth=True)):
                return None
            else:
                done[key] = "auth_failed" if data["status"] == "auth_failed" else data["failure_kind"]
        if not calls or next(iter(calls)) != first or calls.keys() != done.keys():
            return None
        return VoidCredential(node, state.cycle, item.round, first, done[next(reversed(calls))])

    def finish_failed_repair(self, expected: NodeState, mid: str, evidence: dict[str, Any] | None = None) -> bool:
        """Close a failed or rejected output without refunding it or accepting its files.

        Without evidence it gives up on a call that left no result. Only an explicit retry of the node may do that.
        """
        node = expected.node
        tid = node.target_id if node.node_kind == "task" else None
        item = registered_dispatch(expected)
        retried = evidence is None
        if not item or expected.merge_intent or not retried and (
                evidence.get("result") not in ("blocked", "rejected", "gate_failed")
                or evidence.get("baseline", {}).get("candidate") != asdict(item.input_candidate)
                or evidence.get("baseline", {}).get("round") != item.round
                or evidence.get("node_kind") != node.node_kind or evidence.get("target_id") != node.target_id
                or evidence.get("cycle") != expected.cycle or evidence.get("issue_ids") != list(item.issue_ids)
                or not re.fullmatch("repair/[0-9a-f]{32}", evidence.get("evidence_key", ""))
                or evidence["evidence_key"] != "repair/" + str(evidence.get("operation_id"))
                or not re.fullmatch("[0-9a-f]{64}", evidence.get("details_digest", ""))):
            return False
        with self._write_transaction() as conn:
            if (self._repair_state(conn, node) != expected or self._cycle_superseded(conn, expected.candidate) != retried
                    or self._repair_contract(conn, node.run_id) != Contract.V1):
                return False
            # What this round has already put on the milestone branch.
            applied = None if tid else conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND milestone_id=? AND kind='milestone_fix_applied' AND id > "
                "(SELECT MAX(id) FROM events WHERE run_id=? AND milestone_id=? AND kind='repair_round_registered') "
                "ORDER BY id DESC LIMIT 1", (node.run_id, mid) * 2).fetchone()
            if retried:
                evidence = dict(result="retried", evidence_key="retried", candidate=json.loads(applied[0])[
                    "integrated_candidate"] if applied else asdict(expected.candidate))
            else:
                root = run_directory(Path(self._find_run_row(conn, node.run_id)["repo_path"]), node.run_id)
                path = root / (evidence["evidence_key"] + ".json")
                if (path.resolve().parent != root.resolve() / "repair" or path.is_symlink() or not path.is_file()
                        or hashlib.sha256(path.read_bytes()).hexdigest() != evidence["details_digest"]):
                    return False
            # Unknown or only partially paired calls remain in flight. A receipt is not
            # evidence of completion unless it belongs to the actual final writer.
            calls, done = {}, {}
            for row in self._query_events_by_kinds(
                conn, node.run_id, ("role_invoked", "role_completed"),
                columns="kind, payload_json", extra_where="task_id IS ? AND milestone_id = ?",
                extra_params=(tid, mid),
            ):
                data = json.loads(row["payload_json"])
                if (data.get("purpose") != node.node_kind + "_repair" or data.get("target_id") != node.target_id
                        or data.get("cycle") != expected.cycle or data.get("round") != item.round
                        or data.get("candidate_id") != item.input_candidate.candidate_id):
                    continue
                key = data.get("call_id")
                if not key or key in done:
                    return False
                if row["kind"] == "role_invoked":
                    if key in calls or data.get("attempt") != len(calls) + 1:
                        return False
                    calls[key] = data
                elif key not in calls or any(data.get(k) != v for k, v in calls[key].items()):
                    return False
                else:
                    done[key] = data
            if not calls or calls.keys() != done.keys() and not retried:
                return False
            attempts = tuple(RepairAttempt(c["attempt"], c["provider"] + ":" + c["model"], c["artifact_key"])
                             for c in calls.values())
            failed = replace(item, attempts=attempts, failure_key=evidence["evidence_key"])
            state = expected
            if node.node_kind == "milestone" and evidence["candidate"] != asdict(expected.candidate):
                # A scoped integration can be committed in Git before its gate fails.
                # Rebind only to the exact squash proved by the same integration receipt.
                # After an explicit retry that repair is complete. It only lacks its gates and its review.
                from . import git_ops

                row = json.loads(applied[0]) if applied else {}
                if not row.get("scoped") or row.get("integrated_candidate") != evidence["candidate"]:
                    return False
                raw = row["intent"]
                source = Candidate(**{**raw["candidate"], "node": node})
                intent = MergeIntent(**{**raw, "candidate": source, "path": MergePath.INTERNAL})
                candidate = Candidate(**{**evidence["candidate"], "node": node})
                repo = Path(self._find_run_row(conn, node.run_id)["repo_path"])
                git_ops.check_candidate_ref(repo, candidate)
                proof = git_ops.read_merge_facts(repo, intent, allow_descendant=retried)  # a handback adds commits
                if (not proof or raw != asdict(intent) or candidate.cycle != expected.cycle
                        or asdict(candidate) != row["integrated_candidate"] or candidate.tree_sha != intent.expected_tree
                        or candidate.candidate_sha != proof.result_sha or candidate.base_sha != item.input_candidate.base_sha
                        or row["source_candidate"] != asdict(source) or source.cycle != expected.cycle):
                    return False
                failed = replace(failed, output_candidate=candidate, failure_key=None if retried else failed.failure_key)
                state = apply_round(expected, failed) if retried else replace(
                    expected, candidate=candidate, pending=None, approval=None, gate_suite=None,
                    superseded_candidates=(*expected.superseded_candidates, expected.candidate))
            state = replace(state, rounds=(*expected.rounds[:-1], failed), revision=expected.revision + 1)
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (state.revision, json.dumps(asdict(state)), node.run_id, node.node_kind, node.target_id))
            if not retried:
                self._log_event_in_conn(conn, node.run_id, "repair_scope_checked", task_id=tid,
                                        milestone_id=mid, payload=evidence)
            kind = "repair_attempt_failed" if failed.failure_key else "repair_round_finished"
            self._log_event_in_conn(conn, node.run_id, kind, task_id=tid, milestone_id=mid,
                                    payload=dict(node_kind=node.node_kind, target_id=node.target_id, cycle=state.cycle,
                                                 round=item.round, call_id=next(reversed(calls)), revision=state.revision,
                                                 candidate_id=state.candidate.candidate_id, repairs_used=state.repairs_used,
                                                 input_candidate_id=item.input_candidate.candidate_id,
                                                 result=evidence["result"], evidence_key=failed.failure_key))
            return True

    def reopen_integrated_repair(self, state: NodeState) -> NodeState:
        """The gates failed on a repair that a retry had kept. Its issues need another repair on top of that commit."""
        node = state.node
        if not state.rounds or state.current_rounds:
            return state
        failed = replace(state, revision=state.revision + 1,
                         rounds=(*state.rounds[:-1], replace(state.rounds[-1], failure_key="gate_failed")))
        if not repair_trigger(failed):
            return state
        with self._write_transaction() as conn:
            if self._repair_state(conn, node) != state:
                raise SchemaValidationError("Stale repair state")
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (failed.revision, json.dumps(asdict(failed)), node.run_id, node.node_kind, node.target_id))
        return failed

    def void_unstarted_task(self, state: NodeState) -> bool:
        with self._write_transaction() as conn:
            if self._repair_state(conn, state.node) != state:
                return False
            proof = self._task_void_credential(conn, state)
            if not proof:
                return False
            item = replace(state.rounds[-1], billing_status="voided", void_reason=proof.reason)
            return self.commit_repair(state.node, item, expected_revision=state.revision,
                                      request_id=item.trigger_review_id, operation_id=proof.operation_id,
                                      _conn=conn) is not None

    @staticmethod
    def _milestone_void_evidence(conn: sqlite3.Connection, state: NodeState, reason: str) -> str:
        """Bind a refund to this registration and its actual provider or gate failure."""
        node = state.node
        item = state.rounds[-1]
        calls, invoked = {}, {}
        started = failed = None
        environment = False
        for row in StateStore._query_events_by_kinds(
            conn, node.run_id,
            ("role_invoked", "role_completed", "repair_scope_checked", "gate_started", "gate_receipt"),
            columns="kind, payload_json", extra_where="milestone_id = ? AND task_id IS NULL",
            extra_params=(node.target_id,),
        ):
            data = json.loads(row["payload_json"])
            if row["kind"] == "gate_started":
                started, failed, environment = data, None, False
                continue
            if row["kind"] == "gate_receipt":
                if (started and started.get("gate_suite_id") and data.get("environment_error")
                        and all(started.get(k) == data.get(k) for k in
                                ("gate_suite_id", "candidate", "index", "commands", "command", "checkout"))):
                    failed = data.get("candidate")
                    environment = bool(item.output_candidate and failed == asdict(item.output_candidate))
                continue
            if row["kind"] == "repair_scope_checked":
                if (failed and data.get("candidate") == failed and data.get("charge_id") in calls
                        and data.get("environment_error") is True):
                    environment = True
                continue
            if (data.get("purpose") != "milestone_repair" or data.get("cycle") != state.cycle
                    or data.get("round") != item.round or data.get("candidate_id") != item.input_candidate.candidate_id):
                continue
            key = data["call_id"]
            if row["kind"] == "role_invoked":
                if data.get("self_heal"):
                    raise SchemaValidationError("Heal has a separate charge")
                if not key or key in calls or data.get("attempt") != len(calls) + 1:
                    raise SchemaValidationError("Ambiguous milestone void evidence")
                calls[key] = None
                invoked[key] = data
            elif key in calls:
                if calls[key] is not None or any(k not in data or data[k] != v for k, v in invoked[key].items()):
                    raise SchemaValidationError("Mismatched milestone void evidence")
                failure = data.get("failure_kind")
                if any(data.get(k) for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd")):
                    calls[key] = "metered"
                elif data.get("status") == "error" and failure in ("startup_error", "template_error"):
                    calls[key] = failure
                else:
                    calls[key] = data.get("status", "unknown")
        refundable = ("startup_error", "template_error", "auth_failed")
        if not calls or not (reason == "gate_environment" and environment
                             or reason in (*refundable, "auth_expired") and all(v in refundable for v in calls.values())
                             and calls[next(reversed(calls))] == ("auth_failed" if reason == "auth_expired" else reason)):
            raise SchemaValidationError("Missing milestone void evidence")
        return next(iter(calls))

    def void_unstarted_milestone(self, state: NodeState, reason: str | None = None) -> bool:
        """Never refund a fallback chain that already contains a real execution."""
        with self._write_transaction() as conn:
            if state.node.node_kind != "milestone" or self._repair_state(conn, state.node) != state:
                raise SchemaValidationError("Stale milestone charge")
            item = registered_dispatch(state)
            if not item or state.merge_intent:
                return False
            reasons = (reason,) if reason else ("startup_error", "template_error", "auth_failed", "gate_environment")
            for cause in reasons:
                try:
                    key = self._milestone_void_evidence(conn, state, cause)
                except SchemaValidationError:
                    continue
                change = replace(item, billing_status="voided", void_reason=cause)
                return self.commit_repair(state.node, change, expected_revision=state.revision,
                                          request_id=item.trigger_review_id, operation_id="void/" + key,
                                          _conn=conn) is not None
            return False

    def void_repair_heal(self, state: NodeState, call_id: str, reason: str | None = None) -> bool:
        """Refund only the latest independently charged mechanical attempt, once."""
        from .report import unstarted_call

        node = state.node
        task = node.node_kind == "task"
        item = state.rounds[-1]
        key = (node.run_id, node.node_kind, node.target_id)
        if not registered_dispatch(state) or state.merge_intent:
            return False
        with self._write_transaction() as conn:
            if self._repair_state(conn, node) != state:
                return False
            calls, starts = {}, {}
            environment = False
            for row in self._query_events_by_kinds(
                conn, node.run_id,
                ("role_invoked", "role_completed", "repair_scope_checked", "repair_heal_voided"),
                columns="kind, payload_json",
            ):
                data = json.loads(row["payload_json"])
                if (data.get("node_kind"), data.get("target_id"), data.get("cycle")) != (*key[1:], state.cycle):
                    continue
                if row["kind"] == "repair_heal_voided" and data["call_id"] == call_id:
                    return False
                if row["kind"] == "repair_scope_checked":
                    environment |= data.get("charge_id") == call_id and data.get("environment_error") is True
                    continue
                if data.get("round") != item.round or data.get("purpose") != node.node_kind + "_repair":
                    continue
                if data.get("candidate_id") != item.input_candidate.candidate_id:
                    return False
                cid = data["call_id"]
                if row["kind"] == "role_invoked":
                    if data.get("self_heal"):
                        calls.clear()
                        starts.clear()
                        if cid != call_id:
                            continue
                    if calls or cid == call_id and data.get("self_heal"):
                        if cid in starts or (starts and data.get("attempt") != starts[next(reversed(starts))]["attempt"] + 1):
                            return False
                        starts[cid], calls[cid] = data, None
                elif cid in starts:
                    if calls[cid] is not None or any(data.get(k) != v for k, v in starts[cid].items()):
                        return False
                    if unstarted_call(starts[cid], data, allow_auth=True):
                        calls[cid] = "auth_failed" if data["status"] == "auth_failed" else data["failure_kind"]
                    else:
                        calls[cid] = "executed"
            if not calls or any(value is None for value in calls.values()):
                return False
            if reason == "gate_environment":
                if task or not environment:
                    return False
            else:
                if "executed" in calls.values():
                    return False
                actual = calls[next(reversed(calls))]
                if reason is not None and actual != reason:
                    return False
                reason = actual
            if task:
                updated = conn.execute("UPDATE tasks SET self_heal_count=self_heal_count-1 "
                                       "WHERE run_id=? AND id=? AND self_heal_count>0", (node.run_id, node.target_id))
                if not updated.rowcount:
                    raise SchemaValidationError("Missing mechanical charge")
            refunded = replace(state, revision=state.revision + 1, repairs_used=state.repairs_used - int(not task))
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (refunded.revision, json.dumps(asdict(refunded), ensure_ascii=False), *key))
            payload = dict(operation_id="void-" + call_id, call_id=call_id, call_ids=list(calls), cycle=state.cycle,
                           node_kind=node.node_kind, target_id=node.target_id, void_reason=reason,
                           round=item.round if task else state.repairs_used, repairs_used=refunded.repairs_used)
            self._log_event_in_conn(conn, node.run_id, "repair_heal_voided", payload=payload,
                                    task_id=node.target_id if task else None,
                                    milestone_id=None if task else node.target_id)
            if not task:
                self._log_event_in_conn(conn, node.run_id, "milestone_fix_round_voided",
                                        milestone_id=node.target_id, payload=payload)
            return True

    def commit_repair(
        self, node: NodeKey, change: NodeState | ReviewDispatch | Review | ReviewFailure | RepairRound | CycleOpening, *,
        operation_id: str, expected_revision: int | None, request_id: str | None,
        children: tuple[NodeState, ...] = (), deferral_ids: tuple[str, ...] | None = None,
        entry: Literal["review", "takeover", "milestone_repair"] = "review",
        _conn: sqlite3.Connection | None = None,
    ) -> NodeState | None:
        """NodeState is insert-only. Pass the previous pending ID and revision for updates.

        Replay returns the current snapshot. A stale operation records one discard and
        returns None. Only prepared, normalized values enter this transaction.
        """
        if not operation_id.strip():
            raise SchemaValidationError("Missing repair operation ID")
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
            raise SchemaValidationError("Invalid expected revision")
        key = (node.run_id, node.node_kind, node.target_id)
        fingerprint = hashlib.sha256(json.dumps(
            [type(change).__name__, entry, request_id, asdict(change)], sort_keys=True,
        ).encode()).hexdigest()
        with (nullcontext(_conn) if _conn is not None else self._connect()) as conn:
            if _conn is None:
                conn.execute("BEGIN IMMEDIATE")
            if self._repair_contract(conn, node.run_id) != Contract.V1:
                raise SchemaValidationError("Legacy run cannot acquire repair state")
            current = self._repair_state(conn, node)
            if isinstance(change, (ReviewDispatch, Review)) and change.request.no_commands:
                if node.node_kind == "task":
                    row = conn.execute("SELECT spec_json FROM tasks WHERE run_id=? AND id=?",
                                       (node.run_id, node.target_id)).fetchone()
                    required = json.loads(row[0]).get("verify_cmd") if row else True
                else:
                    row = conn.execute("SELECT gate_commands_json FROM milestones WHERE run_id=? AND id=?",
                                       (node.run_id, node.target_id)).fetchone()
                    required = json.loads(row[0]) if row else True
                    if self._open_scope_deferrals_in_conn(conn, node.run_id, node.target_id):
                        required = True
                if required:
                    raise SchemaValidationError("Registered plan requires real gate receipts")
            prior = conn.execute(
                "SELECT fingerprint,applied FROM review_repair_operations "
                "WHERE run_id=? AND node_kind=? AND target_id=? AND operation_id=?", (*key, operation_id),
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise SchemaValidationError("Conflicting repair operation ID")
                return current if prior["applied"] else None

            event: dict[str, Any] = {"operation_id": operation_id, "node_kind": node.node_kind,
                                     "target_id": node.target_id, "request_id": request_id}
            if current is None:
                if isinstance(change, NodeState) and self._cycle_superseded(conn, change.candidate):
                    raise SchemaValidationError("Stale initial repair cycle")
                if (not isinstance(change, NodeState) or change.node != node or expected_revision is not None
                        or request_id is not None or change.issues or change.reviews or change.rounds
                        or change.revision or change.valid_rejects or change.repairs_used
                        or change.superseded_candidates):
                    raise SchemaValidationError("Expected initial repair state")
                if change.pending:
                    valid = (entry == "review" and change.pending.kind == "review"
                             and not change.pending.request.correction)
                else:
                    valid = entry == ("takeover" if node.node_kind == "task" else "milestone_repair")
                if not valid:
                    raise SchemaValidationError("Invalid repair entry")
                if change.approval or change.merge_intent:
                    raise SchemaValidationError("Cannot seed decisions or merge intents")
                state = change
                if entry == "takeover":
                    state = replace(change, duty=change.duty.triggered(takeover=True))
                kind = "repair_started"
                event["entry"] = entry
                # Pin the server-selected snapshot at the first v1 state transition.
                # Review request IDs can change on a retry, but the run input cannot.
                original = conn.execute(
                    "SELECT repo_path, rfc_snapshot_path FROM runs WHERE id=?", (node.run_id,)
                ).fetchone()
                directory = run_directory(Path(original["repo_path"]), node.run_id)
                if original["rfc_snapshot_path"] or (directory / "00_RFC.md").is_file():
                    from .evidence import run_snapshot_path
                    snapshot = run_snapshot_path(directory, original["rfc_snapshot_path"])
                    if snapshot is None or not snapshot.is_file():
                        raise SchemaValidationError("Missing or unsafe RFC snapshot")
                    event["rfc_sha256"] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
                conn.execute(
                    "INSERT INTO review_repair_state(run_id,node_kind,target_id,revision,state_json) VALUES (?,?,?,?,?)",
                    (*key, state.revision, json.dumps(asdict(state), ensure_ascii=False)),
                )
            else:
                if not isinstance(change, CycleOpening) and self._cycle_superseded(conn, current.candidate):
                    raise SchemaValidationError("Repair belongs to a superseded retry cycle")
                pending = current.pending.request if current.pending else None
                if pending is None and isinstance(change, RepairRound):
                    pending = repair_trigger(current)
                if isinstance(change, (Review, ReviewFailure)):
                    event.update(review_id=change.request.review_id,
                                 review_kind=change.request.review_kind, correction=change.request.correction,
                                 artifact_key=change.artifact_key,
                                 reviewed_candidate_id=change.request.candidate.candidate_id)
                replayed_review = isinstance(change, Review) and any(a.review == change for a in current.reviews)
                replayed_round = (
                    isinstance(change, RepairRound)
                    and (change.output_candidate is not None or change.billing_status == "voided")
                    and change.trigger_review_id == request_id
                    and change in current.rounds
                )
                if replayed_review or replayed_round:
                    # A second delivery of the same terminal result only binds its new ID.
                    conn.execute("INSERT INTO review_repair_operations VALUES (?,?,?,?,?,1)",
                                 (*key, operation_id, fingerprint))
                    return current
                if expected_revision != current.revision:
                    reason = "stale_revision"
                elif request_id != (pending.review_id if pending else None):
                    reason = "stale_request"
                elif isinstance(change, (Review, ReviewFailure)) and current.pending != Pending("review", change.request):
                    reason = "stale_review"
                elif any(self._repair_state(conn, child.node) != child for child in children):
                    reason = "stale_child"
                elif deferral_ids is not None and tuple(self._open_scope_deferrals_in_conn(
                        conn, node.run_id, node.target_id)) != deferral_ids:
                    reason = "stale_deferrals"
                else:
                    reason = ""
                if reason:
                    state = current
                    kind = "repair_result_discarded"
                    event["reason"] = reason
                elif isinstance(change, ReviewFailure):
                    kind = "review_unavailable" if change.unavailable else "review_invalid"
                    event["error"] = change.error
                    request = change.request
                    if not request.correction and not change.unavailable:
                        dispatch = ReviewDispatch(replace(request, correction=1), current.gate_suite)
                        state = replace(queue_review(current, dispatch), correction_error=change.error)
                        event["action"] = "correct"
                    else:
                        task_id = node.target_id if node.node_kind == "task" else None
                        milestone_id = node.target_id if not task_id else conn.execute(
                            "SELECT milestone_id FROM tasks WHERE run_id=? AND id=?", (node.run_id, task_id)
                        ).fetchone()[0]
                        decision_id = self._open_decision_in_conn(
                            conn, node.run_id, "general", milestone_id, task_id, current.candidate.candidate_sha,
                            prompt=("评审材料超出容量，请先人工拆分。批准仅重审原候选，拒绝将保持暂停。"
                                    if change.needs_split else
                                    (f"评审未完成。{change.error}。" if change.unavailable else
                                     f"评审补正仍无效。{change.diagnostic}。")
                                    + "批准仅对原候选重新评审，拒绝将保持暂停。"),
                            reason=rs.ERROR_UNSATISFIABLE if change.error.startswith(rs.ERROR_UNSATISFIABLE)
                            else "review_only",
                        )
                        state = self._repair_state(conn, node)
                        event.update(action="wait", decision_id=decision_id)
                elif isinstance(change, Review):
                    state = apply_review(current, change)
                    kind = "review_issues_updated"
                    event.update(artifact_key=change.artifact_key,
                                 verdict=state.reviews[-1].effective_verdict.value)
                    for disposition in ("new_finding", "persistent", "regression", "resolved"):
                        event[disposition] = [i.id for i in state.issues if i.last_review_id == change.request.review_id
                                              and i.history[-1].disposition == disposition]
                elif isinstance(change, ReviewDispatch):
                    state = queue_review(current, change)
                    kind = "review_requested"
                elif isinstance(change, RepairRound):
                    if node.node_kind == "task" and change.billing_status == "voided":
                        proof = self._task_void_credential(conn, current)
                        if (not proof or operation_id != proof.operation_id or change.void_reason != proof.reason
                                or not proof.applies_to(current, call_id=operation_id.rsplit("/", 1)[-1])):
                            raise SchemaValidationError("Missing or mismatched task void evidence")
                        event["call_id"] = proof.call_id
                    refund = node.node_kind == "milestone" and change.billing_status == "voided"
                    if refund:
                        if not current.rounds:
                            raise SchemaValidationError("Missing milestone charge")
                        event["call_id"] = self._milestone_void_evidence(conn, current, change.void_reason)
                    if refund and change.output_candidate:
                        # Ordinary fixes are already integrated when their first gate fails to start.
                        last = current.rounds[-1]
                        if (last.billing_status != "charged" or last.issue_ids or current.pending
                                or current.gate_suite or current.candidate != last.output_candidate
                                or change != replace(last, billing_status="voided", void_reason="gate_environment")):
                            raise SchemaValidationError("Cannot refund a closed milestone round")
                        state = replace(current, rounds=(*current.rounds[:-1], change),
                                        repairs_used=current.repairs_used - 1, revision=current.revision + 1)
                    else:
                        state = apply_round(current, change)
                    if change.output_candidate and node.node_kind == "task":
                        routes = conn.execute(
                            "SELECT payload_json FROM events WHERE run_id=? AND task_id=? AND kind='repair_routing' ORDER BY id",
                            (node.run_id, node.target_id))
                        for row in routes:
                            route = json.loads(row[0])
                            if (route.get("phase") == "result" and route.get("actual_target")
                                    and route.get("cycle") == current.cycle and route.get("round") == change.round
                                    and route.get("candidate_id") == current.candidate.candidate_id):
                                takeover = route.get("role_takeover") is True
                                duty = state.duty.triggered(takeover=takeover,
                                                            upgraded=route.get("capability_upgrade") is True)
                                if takeover and route.get("reason") in ("major_rework", "repeated_rejection"):
                                    cause = (TakeoverReason.MAJOR if route["reason"] == "major_rework"
                                             else TakeoverReason.SECOND_MINOR)
                                    duty = replace(duty, takeover_reason=cause)
                                state = replace(state, duty=duty)
                                if route.get("status") == "ok":
                                    conn.execute(
                                        "UPDATE tasks SET current_role=?, escalated=MAX(escalated, ?) "
                                        "WHERE run_id=? AND id=?",
                                        (route["actual_target"]["role"], int(takeover), node.run_id, node.target_id),
                                    )
                    kind = ("repair_round_voided" if change.billing_status == "voided" else
                            "repair_round_finished" if change.output_candidate else "repair_round_registered")
                    event.update(round=change.round, void_reason=change.void_reason, receipt_key=change.receipt_key)
                elif isinstance(change, CycleOpening):
                    # Only the stored event can name the retried nodes; a caller cannot widen it.
                    retries = [dict(row) for row in conn.execute(
                        "SELECT id,run_id,kind,payload_json FROM events WHERE run_id=? AND kind='failure_retried' "
                        "ORDER BY id", (node.run_id,))]
                    stored = next((e for e in retries if e["id"] == change.scope.event_id), None)
                    if (not stored or RetryScope.from_event(stored) != change.scope
                            or node_cycle(retries, node) != change.scope.event_id):
                        raise SchemaValidationError("Retry event does not open this node's cycle")
                    state = open_cycle(current, change)
                    # 修复已完成但还没评审。换周期后，评审的差异仍须从修复前的输入计算。
                    last = current.current_rounds[-1] if current.current_rounds else None
                    if (last and last.output_candidate == current.candidate and not last.failure_key
                            and all(r.review.request.candidate != current.candidate for r in current.current_reviews)):
                        state = replace(state, superseded_candidates=(*state.superseded_candidates, last.input_candidate))
                    kind = "repair_cycle_opened"
                    event.update(previous_cycle=current.cycle, retry_event_id=change.scope.event_id)
                else:
                    raise SchemaValidationError("Cannot overwrite repair state")
                # Opening a review wait has already committed this revision inside the transaction.
                if not reason and event.get("action") != "wait":
                    updated = conn.execute(
                        "UPDATE review_repair_state SET revision=?,state_json=? "
                        "WHERE run_id=? AND node_kind=? AND target_id=? AND revision=?",
                        (state.revision, json.dumps(asdict(state), ensure_ascii=False), *key, expected_revision),
                    )
                    if updated.rowcount != 1:
                        raise SchemaValidationError("Repair revision update failed")
            applied = kind != "repair_result_discarded"
            if applied:
                projection = compatibility_projection(state)
                raw = json.dumps(projection, ensure_ascii=False) if projection else None
                if node.node_kind == "task":
                    cursor = conn.execute(
                        "UPDATE tasks SET last_review_json=?, review_reject_count=?, updated_at=? WHERE run_id=? AND id=?",
                        (raw, state.valid_rejects, time.time(), node.run_id, node.target_id),
                    )
                else:
                    cursor = conn.execute("UPDATE milestones SET review_json=?, updated_at=? WHERE run_id=? AND id=?",
                                          (raw, time.time(), node.run_id, node.target_id))
                if cursor.rowcount != 1:
                    raise SchemaValidationError("Missing repair target")
            conn.execute("INSERT INTO review_repair_operations VALUES (?,?,?,?,?,?)",
                         (*key, operation_id, fingerprint, applied))
            event.update(review_required=state.review_required, review_sources=state.duty.sources,
                         cycle=state.cycle, revision=state.revision, candidate_id=state.candidate.candidate_id,
                         valid_rejects=state.valid_rejects, repairs_used=state.repairs_used,
                         pending_id=state.pending.request.review_id if state.pending else None,
                         unresolved=[i.id for i in state.unresolved])
            self._log_event_in_conn(conn, node.run_id, kind, payload=event,
                                    task_id=node.target_id if node.node_kind == "task" else None,
                                    milestone_id=node.target_id if node.node_kind == "milestone" else None)
            if applied and isinstance(change, Review) and node.node_kind == "task" and (
                    not state.pending or state.pending.kind == "repair"):
                self._log_event_in_conn(
                    conn, node.run_id, "task_review_rejected" if state.pending else "task_review_passed",
                    task_id=node.target_id, actor=change.reviewer, payload=event,
                    message=state.reviews[-1].effective_verdict.value,
                )
            if (applied and isinstance(change, Review) and node.node_kind == "milestone"
                    and state.pending and state.pending.kind == "repair"):
                self._log_event_in_conn(conn, node.run_id, "milestone_rejected", milestone_id=node.target_id,
                                        actor=change.reviewer, payload=event,
                                        message=state.reviews[-1].effective_verdict.value)
            if kind == "repair_round_voided" and node.node_kind == "milestone":
                self._log_event_in_conn(conn, node.run_id, "milestone_fix_round_voided",
                                        milestone_id=node.target_id, payload={**event, "round": current.repairs_used})
            return state if applied else None

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------

    def _settle_exited_executor(self, conn: sqlite3.Connection, run_id: str, token: str) -> None:
        """仅收尾该执行者的未结算调用。没有未启动证据，保留预占的调用和返工。"""
        marked = read_snapshot(conn, run_id)
        executor_id = hashlib.sha256(token.encode()).hexdigest()
        pending = {}
        for event in self._query_events_by_kinds(
            conn, run_id, ("role_invoked", "role_completed"),
            columns="kind, actor, task_id, milestone_id, payload_json",
        ):
            payload = json.loads(event["payload_json"])
            key = payload.get("call_id")
            if event["kind"] == "role_completed":
                pending.pop(key, None)
            elif key and (payload.get("executor_id") == executor_id if marked else
                          payload.get("purpose") not in ("diagnosis", "diagnosis_chat")):
                pending[key] = event, payload
        for event, payload in pending.values():
            self._log_event_in_conn(
                conn, run_id, "role_completed", actor=event["actor"], task_id=event["task_id"],
                milestone_id=event["milestone_id"], message="Executor exited before reporting a result",
                payload=dict(payload, status="error", failure_kind="executor_exited"),
            )
        if pending:
            self._settle_phase(conn, run_id)

    @staticmethod
    def _release_busy_tasks(conn, run_id, run, now, *, legacy=False):
        statuses = (*_BUSY_TASK_STATUSES, "IN_PROGRESS") if legacy else _BUSY_TASK_STATUSES
        busy = ", ".join("?" for _ in statuses)
        if run and run["status"] == RunStatus.FAILED:
            conn.execute(f"UPDATE tasks SET status = ?, last_error = COALESCE(NULLIF(last_error, ''), ?), updated_at = ? "
                         f"WHERE run_id = ? AND status IN ({busy})",
                         (TaskStatus.FAILED.value, run["summary"] or "Run failed", now, run_id, *statuses))
        else:
            conn.execute(f"UPDATE tasks SET status = ?, updated_at = ? WHERE run_id = ? AND status IN ({busy})",
                         (TaskStatus.PENDING.value, now, run_id, *statuses))

    @staticmethod
    def _all_decisions_answered(conn: sqlite3.Connection, run_id: str) -> bool:
        # An empty decision table is not evidence that a legacy wait was answered.
        return bool(conn.execute("SELECT MIN(status != 'open') FROM run_decisions WHERE run_id=?",
                                 (run_id,)).fetchone()[0])

    def _reap_stale_locks_in_conn(self, conn: sqlite3.Connection) -> bool:
        """Clean up lock rows owned by dead OS processes and recover stranded state."""
        rows = conn.execute(
            "SELECT run_id, token, NULL FROM run_execution_locks UNION ALL "
            "SELECT run_id, token, call_id FROM diagnosis_dispatch_locks"
        )
        dead = [row for row in rows if not _is_lock_token_alive(row["token"])]
        if not dead:
            return False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        self._publish_receipts(conn)
        now = time.time()
        reaped_any = False
        for rid, tok, call_id in dead:
            if self.workspace and not self._find_run_row(conn, rid):
                continue
            if call_id is not None:
                # 诊断不持有运行执行权。只处理仍归这个进程的调用，不改变在途任务。
                removed = conn.execute(
                    "DELETE FROM diagnosis_dispatch_locks WHERE run_id=? AND call_id=? AND token=?",
                    (rid, call_id, tok),
                )
                if removed.rowcount:
                    self._settle_exited_executor(conn, rid, tok)
                    reaped_any = True
                continue
            if self._recover_run_executor(conn, rid, tok, now):
                reaped_any = True
        return reaped_any

    def _recover_run_executor(self, conn: sqlite3.Connection, rid: str, tok: str, now: float) -> bool:
        """Recover an interrupted executor only if its token still owns the run."""
        removed = conn.execute("DELETE FROM run_execution_locks WHERE run_id = ? AND token = ?", (rid, tok))
        if not removed.rowcount:
            return False
        run = conn.execute("SELECT status, summary FROM runs WHERE id = ?", (rid,)).fetchone()
        stop = conn.execute("SELECT had_executor FROM run_stop_requests WHERE run_id = ?", (rid,)).fetchone()
        if stop:
            conn.execute("UPDATE run_stop_requests SET had_executor = 1 WHERE run_id = ?", (rid,))
        else:
            self._release_busy_tasks(conn, rid, run, now, legacy=True)
        # Approval leaves the run waiting while the executor drains. A crash must
        # still offer manual resume, but a legacy blocker can outlive its decision.
        answered = (
            run and run["status"] == RunStatus.WAITING_HUMAN and not stop
            and self._all_decisions_answered(conn, rid) and not self._has_waiting_tasks(conn, rid)
            and not conn.execute("SELECT 1 FROM milestones WHERE run_id=? AND status=? LIMIT 1",
                                 (rid, TaskStatus.WAITING_HUMAN)).fetchone()
            and not self._pending_milestone_signoff(conn, rid)
            and not self._phase_state(conn, rid).get("limit_pause")
        )
        if run and (run["status"] in (RunStatus.RUNNING, RunStatus.PLANNING) or answered):
            msg = "Recovered after unexpected executor exit"
            conn.execute(
                "UPDATE runs SET status = ?, summary = ?, updated_at = ? WHERE id = ?",
                (RunStatus.PAUSED.value, run["summary"] if (stop and run["summary"]) else msg, now, rid),
            )
            conn.execute(
                "INSERT INTO events (run_id, kind, message, created_at) VALUES (?, 'executor_recovered', ?, ?)",
                (rid, msg, now),
            )
        self._settle_exited_executor(conn, rid, tok)
        return True

    def _conflicting_run(self, conn: sqlite3.Connection, run: sqlite3.Row) -> str | None:
        """Find other reservations or executors in the same repository."""
        self._reap_stale_locks_in_conn(conn)
        placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
        status_test = f"(archived_at IS NULL AND status IN ({placeholders}))"
        if not run["start_sha"]:
            # Legacy callers retain their historical queued-run behavior, but
            # must not overlap a lineage run or a live executor.
            status_test = f"(archived_at IS NULL AND start_sha IS NOT NULL AND status IN ({placeholders}))"
        row = conn.execute(
            f"SELECT id FROM runs WHERE repo_path = ? AND id != ? AND ({status_test} "
            "OR EXISTS (SELECT 1 FROM run_execution_locks WHERE run_id = runs.id) "
            "OR (status != ? AND EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id))) LIMIT 1",
            (run["repo_path"], run["id"], *(s.value for s in _ACTIVE_RUN_STATUSES), RunStatus.SUPERSEDED.value),
        ).fetchone()
        return row["id"] if row else None

    def create_run(
        self,
        repo_path: Path,
        rfc_path: Path,
        mode: str = "overnight",
        plan_path: Path | None = None,
        model_overrides: dict[str, str] | None = None,
        run_id: str | None = None,
        *,
        approval_policy: ApprovalPolicy | None = None,
        guided_launch_selection: dict[str, Any] | None = None,
        cfg: BatonConfig | None = None,
    ) -> str:
        if plan_path is not None:
            plan_path = resolve_plan_file(repo_path, plan_path)
        now = time.time()
        rid = run_id or f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        snapshot = run_directory(repo_path, rid) / "00_RFC.md"
        made_snapshot = False
        try:
            with self._write_transaction(reap=True) as conn:
                placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
                active = conn.execute(
                    f"SELECT id FROM runs WHERE repo_path = ? AND "
                    f"((archived_at IS NULL AND start_sha IS NOT NULL AND status IN ({placeholders})) "
                    "OR EXISTS (SELECT 1 FROM run_execution_locks WHERE run_id = runs.id) "
                    "OR (status != ? AND EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id))) LIMIT 1",
                    (str(repo_path.resolve()), *(s.value for s in _ACTIVE_RUN_STATUSES), RunStatus.SUPERSEDED.value),
                ).fetchone()
                if active:
                    raise ActiveRunError(f"Repository already has active run {active['id']}")
                if conn.execute("SELECT 1 FROM runs WHERE id = ?", (rid,)).fetchone():
                    raise ValueError(f"Run {rid} already exists")
                snapshot_path = None
                # Keep the historical missing-RFC behavior: execute_run reports
                # the missing input. Existing files are frozen at creation.
                if rfc_path.is_file():
                    content = rfc_path.read_bytes()
                    snapshot.parent.mkdir(parents=True, exist_ok=True)
                    with snapshot.open("xb") as handle:
                        made_snapshot = True
                        handle.write(content)
                    snapshot_path = str(snapshot)
                conn.execute(
                    """
                    INSERT INTO runs (
                        id, repo_path, rfc_path, plan_path, mode, status,
                        model_overrides_json, created_at, updated_at, rfc_snapshot_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid, str(repo_path.resolve()), str(rfc_path.resolve()),
                        str(plan_path.resolve()) if plan_path else None, mode, RunStatus.PENDING.value,
                        json.dumps(model_overrides or {}, ensure_ascii=False), now, now, snapshot_path,
                    ),
                )
                marker = root_snapshot(conn, repo_path, rid, cfg, approval_policy, guided_launch_selection or {})
                self._log_run_creation(conn, rid, mode, approval_policy, guided_launch_selection, marker)
        except BaseException:
            if made_snapshot:
                snapshot.unlink(missing_ok=True)
                try:
                    snapshot.parent.rmdir()
                except OSError:
                    pass
            raise
        return rid

    def create_lineage_run(
        self, repo_path: Path, run_id: str, *, parent_run_id: str | None,
        mode: str, plan_path: Path | None, model_overrides: dict[str, str] | None,
        prepare: Callable[[dict[str, Any] | None], tuple[Path, str]],
        base_ref: str = "main",
        approval_policy: ApprovalPolicy | None = None,
        guided_launch_selection: dict[str, Any] | None = None,
        cfg: BatonConfig | None = None,
    ) -> str:
        """Reserve one repository run and supersede its settled parent atomically.

        ``prepare`` writes the immutable snapshot and branch under the same
        reservation; the caller cleans up its own artifacts if this fails.
        Only unmarked revisions can replace the parent's baseline with an explicit policy.
        """
        repo = str(repo_path.resolve())
        if plan_path is not None:
            plan_path = resolve_plan_file(repo_path, plan_path)
        with self._write_transaction(reap=True) as conn:
            placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
            active = conn.execute(
                f"SELECT id FROM runs WHERE repo_path = ? AND ((archived_at IS NULL AND status IN ({placeholders})) "
                "OR EXISTS (SELECT 1 FROM run_execution_locks WHERE run_id = runs.id) "
                "OR (status != ? AND EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id)))",
                (repo, *(s.value for s in _ACTIVE_RUN_STATUSES), RunStatus.SUPERSEDED.value),
            ).fetchall()
            conflicting = [row["id"] for row in active if row["id"] != parent_run_id]
            if conflicting:
                raise ActiveRunError(f"Repository already has active run {conflicting[0]}")
            if conn.execute("SELECT 1 FROM runs WHERE id = ?", (run_id,)).fetchone():
                raise ValueError(f"Run {run_id} already exists")
            # Existing task/milestone branches use the last six ID characters.
            # Reusing a suffix could silently attach a run to an old branch.
            if conn.execute("SELECT 1 FROM runs WHERE repo_path = ? AND substr(id, -6) = ? LIMIT 1",
                            (repo, run_id[-6:])).fetchone():
                raise ValueError(f"Run ID {run_id} shares an existing branch suffix")
            parent = None
            if parent_run_id is not None:
                row = conn.execute("SELECT * FROM runs WHERE id = ?", (parent_run_id,)).fetchone()
                if not row or row["repo_path"] != repo:
                    raise ValueError(f"Parent run {parent_run_id} not found in this repository")
                parent = dict(row)
                self._ensure_no_background_approval(conn, parent_run_id)
                stop = conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (parent_run_id,)).fetchone()
                if parent["archived_at"] is not None:
                    raise RunTerminalError(parent_run_id, "ARCHIVED")
                if parent["status"] in (RunStatus.COMPLETED, RunStatus.FAILED):
                    raise RunTerminalError(parent_run_id, parent["status"])
                if parent["status"] == RunStatus.SUPERSEDED and not stop:
                    raise RunTerminalError(parent_run_id, parent["status"])
                if stop and parent["status"] != RunStatus.SUPERSEDED:
                    raise ActiveRunError(f"Run {parent_run_id} is still stopping for replan")
                if conn.execute("SELECT 1 FROM runs WHERE parent_run_id = ?", (parent_run_id,)).fetchone():
                    raise ActiveRunError(f"Run {parent_run_id} already has a revision")
                if parent["status"] in (RunStatus.RUNNING, RunStatus.PLANNING):
                    raise ActiveRunError(f"Run {parent_run_id} must be stopped before revision")
                busy = ", ".join("?" for _ in _BUSY_TASK_STATUSES)
                if (conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (parent_run_id,)).fetchone()
                    or conn.execute(f"SELECT 1 FROM tasks WHERE run_id = ? AND status IN ({busy}) LIMIT 1",
                                    (parent_run_id, *(s.value for s in _BUSY_TASK_STATUSES))).fetchone()):
                    raise ActiveRunError(f"Run {parent_run_id} still has work in flight")
                if not parent["result_sha"]:
                    raise ValueError(f"Parent run {parent_run_id} has no result SHA")
                marker = read_snapshot(conn, parent_run_id)
                if marker:
                    selected = guided_launch_selection or {}
                    marker, opening, token = self._revision_offer(conn, parent, marker, cfg, selected.get("workspace"))
                    if "unattended" in selected:
                        check_offer(cfg, selected, token)
                    if "pause_after_plan" in selected:
                        marker = replace(marker, pause_after_plan=selected["pause_after_plan"])
                elif approval_policy is None or approval_policy.source != "explicit":
                    approval_policy = self._inherited_approval_policy_in_conn(conn, parent_run_id) or approval_policy
            effective_base_ref = (parent["base_ref"] if parent and parent.get("base_ref") else base_ref)
            snapshot, start_sha = prepare(parent)
            now = time.time()
            if parent and parent["status"] != RunStatus.SUPERSEDED:
                conn.execute("UPDATE runs SET status = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                             (RunStatus.SUPERSEDED.value, now, now, parent_run_id))
            conn.execute(
                "INSERT INTO runs (id, repo_path, rfc_path, plan_path, mode, status, model_overrides_json, "
                "created_at, updated_at, parent_run_id, base_ref, start_sha, rfc_snapshot_path) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, repo, str(snapshot), str(plan_path.resolve()) if plan_path else None, mode,
                 RunStatus.PENDING.value, json.dumps(model_overrides or {}, ensure_ascii=False), now, now,
                 parent_run_id, effective_base_ref, start_sha, str(snapshot)),
            )
            if parent_run_id is None:
                marker = root_snapshot(conn, repo_path, run_id, cfg, approval_policy, guided_launch_selection or {})
            self._log_run_creation(conn, run_id, mode, approval_policy, guided_launch_selection, marker)
            if parent_run_id and marker:
                self._log_event_in_conn(conn, run_id, "phase_usage_inherited",
                                        payload=dict(usage=opening["usage"], warned=opening["warned"]))
        return run_id

    def unattended_snapshot(self, run_id: str) -> UnattendedSnapshot | None:
        with self._connect() as conn:
            if self.workspace and self._find_run_row(conn, run_id) is None:
                return None
            return read_snapshot(conn, run_id)

    @staticmethod
    def _phase_state(
        conn: sqlite3.Connection, run_id: str, marker: UnattendedSnapshot | None = None,
    ) -> dict[str, Any]:
        marker = marker or read_snapshot(conn, run_id)
        if not marker:
            return {}
        events = [dict(row) for row in conn.execute(
            "SELECT id,kind,created_at,message,payload_json FROM events WHERE run_id=? ORDER BY id", (run_id,)
        )]
        return phase_state(events, marker)

    @classmethod
    def _check_phase_limits(
        cls, conn: sqlite3.Connection, run_id: str, marker: UnattendedSnapshot | None = None,
        *, require_settled: bool = False,
    ) -> dict[str, Any]:
        state = cls._phase_state(conn, run_id, marker)
        if require_settled and state.get("pending"):
            raise ActiveRunError("还有未结算的调用，请等待结算后再继续")
        if state.get("hits") or state.get("limit_pause"):
            raise ActiveRunError("请等待在途调用结算，并将所有已触顶的上限调高到累计用量以上")
        return state

    @staticmethod
    def _phase_executor_id(conn: sqlite3.Connection, run_id: str) -> str | None:
        row = conn.execute("SELECT token FROM run_execution_locks WHERE run_id=?", (run_id,)).fetchone()
        return hashlib.sha256(row[0].encode()).hexdigest() if row else None

    def _revision_offer(self, conn, parent, marker, cfg, workspace):
        """Read the same inheritance data for preview and for the child creation transaction."""
        rid = parent["id"]
        policy = self._inherited_approval_policy_in_conn(conn, rid)
        if policy is None:
            raise ValueError("Missing parent approval baseline")
        state = self._check_phase_limits(conn, rid, marker, require_settled=True)
        child = inherit_snapshot(marker, policy, limits=PhaseLimits(**state["limits"]))
        child = replace(child, warning=PhaseLimits(**state["warning"]))
        return child, state, confirmation(cfg, workspace, rid, parent["result_sha"], child, state)

    def update_phase_limits(self, run_id: str, limits: PhaseLimits | dict) -> None:
        """仅由人修改整期上限，保留用量，不启动执行器。"""
        with self._write_transaction(reap=True) as conn:
            row = self._require_decision_run(conn, run_id)
            if row["status"] in _TERMINAL_RUN_STATUSES:
                raise RunTerminalError(run_id, row["status"])
            state = self._phase_state(conn, run_id)
            if not state:
                raise ValueError("缺少无人值守快照 unattended_snapshot")
            warning = state["warning"]
            if not isinstance(limits, PhaseLimits):
                updated, limits = patch_lines(warning.copy(), state["limits"].copy(), limits)
                warning = asdict(updated)
            new = asdict(limits)
            pause = state["limit_pause"] or {}
            # 触顶时的执行者仍需封存候选。停车后新取得的锁不属于这次收尾。
            if pause:
                owner = self._phase_executor_id(conn, run_id)
                if state["pending"] or (owner and pause.get("executor_id", owner) == owner):
                    raise ActiveRunError("整期停车正在收尾，请等在途调用结算、执行者退出后再调整上限")
            for key, value in new.items():
                if (value or key in state["required"]) and value <= (state["usage"][key[4:]] or 0):
                    raise ValueError(f"{key} 必须大于本期累计用量")
            self._log_event_in_conn(conn, run_id, "phase_limits_updated", actor="human",
                                    payload=dict(limits=new, previous=state["limits"], warning=warning,
                                                 previous_warning=state["warning"]))
            previous = pause.get("previous_status")
            if previous in (RunStatus.FAILED, RunStatus.READY_FOR_FINAL_GATE):
                # A late diagnosis can suspend a pending decision. Only a human may retry or approve it.
                conn.execute("UPDATE runs SET status=?, summary=? WHERE id=? AND status='PAUSED'",
                             (previous, pause.get("previous_summary"), run_id))

    def save_review_separation_snapshot(
        self, run_id: str, policy: str, snapshot: rs.ActivationSnapshot, *, conn: sqlite3.Connection | None = None,
    ) -> None:
        """Insert once, normally inside the run creation transaction."""
        if policy not in rs.POLICY_VALUES:
            raise ValueError("Invalid review_separation")
        if conn is None:
            with self._write_transaction() as db:
                self.save_review_separation_snapshot(run_id, policy, snapshot, conn=db)
            return
        conn.execute("INSERT INTO run_review_separation VALUES (?, ?, ?)",
                     (run_id, policy, json.dumps(rs.snapshot_to_dict(snapshot))))

    def load_review_separation_snapshot(self, run_id: str) -> tuple[str, rs.ActivationSnapshot]:
        with self._connect() as conn:
            row = conn.execute("SELECT policy, snapshot_json FROM run_review_separation WHERE run_id=?",
                               (run_id,)).fetchone()
        if row is None:
            return "relaxed", rs.snapshot_from_dict(None)
        return row[0], rs.snapshot_from_dict(json.loads(row[1]))

    def repair_writer_source(self, run_id: str, call_id: str) -> rs.Source:
        with self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='repair_routing' "
                                "ORDER BY id DESC", (run_id,))
            for row in rows:
                plan = json.loads(row[0])
                if plan.get("routing_id") == call_id and plan.get("phase") == "plan":
                    return rs.repair_source(plan)
        return "repair"

    def writer_ledger(self, run_id: str) -> rs.WriterLedger:
        with self._connect() as conn:
            rows = self._query_events_by_kinds(
                conn, run_id, (rs.WRITER_EVENT, rs.REVIEWER_EVENT), columns="kind, payload_json",
            )
            return rs.replay((row[0], json.loads(row[1])) for row in rows)

    def _log_run_creation(
        self, conn: sqlite3.Connection, run_id: str, mode: str,
        approval_policy: ApprovalPolicy | None, guided_launch_selection: dict[str, Any] | None,
        marker: UnattendedSnapshot | None,
    ) -> None:
        # Every new run, including a lineage child, starts on the current repair contract. A child
        # carries no counts, authorization or closures from its parent (RFC section 7).
        created = {"repair_contract": REPAIR_CONTRACT}
        if marker:  # kept here and not in the marker, which v1.4.0 could then not read
            parent = conn.execute("SELECT payload_json FROM events WHERE kind='run_created' AND run_id="
                                  "(SELECT parent_run_id FROM runs WHERE id=?)", (run_id,)).fetchone()
            created["rework_metering"] = json.loads(parent[0]).get("rework_metering", 1) if parent else 2
        self._log_event_in_conn(conn, run_id, "run_created", message=f"Run created in {mode} mode", payload=created)
        if marker:
            approval_policy = marker.approval_policy
            self._log_event_in_conn(conn, run_id, SNAPSHOT_EVENT, payload=marker.to_dict())
        if approval_policy is not None:
            self._log_approval_policy_in_conn(conn, run_id, approval_policy)
        if guided_launch_selection is not None:
            selection = dict(guided_launch_selection)
            frozen = selection.pop("_review_separation_snapshot", None)
            if frozen is not None:
                self.save_review_separation_snapshot(run_id, *frozen, conn=conn)
            if selection or "_review_separation_snapshot" not in guided_launch_selection:
                if approval_policy is not None:
                    selection["approval_policy"] = {"gates": list(approval_policy.gates), "preset": approval_policy.preset}
                self._log_event_in_conn(conn, run_id, "guided_launch_selection", payload=selection)

    def claim_run_execution(self, run_id: str) -> str:
        """Claim an executor across processes; reap dead-process locks safely."""
        token = _new_lock_token()
        with self._write_transaction(reap=True) as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise ValueError(f"Run '{run_id}' not found")
            self._repair_contract(conn, run_id)
            if row["archived_at"] is not None:
                raise RunTerminalError(run_id, "ARCHIVED")
            if row["status"] in _TERMINAL_RUN_STATUSES:
                self._ensure_no_background_approval(conn, run_id)
                raise RunTerminalError(run_id, row["status"])
            if conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} is stopping for replan")
            if conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} already has an executor")
            conflict = self._conflicting_run(conn, row)
            if conflict:
                raise ActiveRunError(f"Repository already has active run {conflict}")
            if row["status"] == RunStatus.READY_FOR_FINAL_GATE:
                self._require_final_delivery(conn, run_id, row["result_sha"])
            if row["status"] != RunStatus.PAUSED:
                self._check_phase_limits(conn, run_id)
            self._allow_exhausted_providers(conn)
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)", (run_id, token))
        return token

    @staticmethod
    def _allow_exhausted_providers(conn: sqlite3.Connection) -> None:
        """欠费标记会拦住调用，而只有调用成功才会清掉它。人工批准或引擎启动时放行一次，仍欠费会重新记录。"""
        conn.execute("UPDATE provider_quotas SET quota_kind='', rate_limit_summary='' WHERE quota_kind='billing_exhausted'")

    def release_run_execution(self, run_id: str, token: str, *, cancelled: bool = False) -> None:
        with self._write_transaction() as conn:
            if cancelled:
                self._recover_run_executor(conn, run_id, token, time.time())
                return
            owner = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()
            run = conn.execute("SELECT status, summary FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not owner or owner["token"] != token:
                return
            self._settle_exited_executor(conn, run_id, token)
            # A paused executor already drained its workers. A stop request owns its own cleanup.
            if run and (run["status"] == RunStatus.FAILED or (
                    run["status"] == RunStatus.PAUSED and not conn.execute(
                        "SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone())):
                self._release_busy_tasks(conn, run_id, run, time.time())
            if run and run["status"] == RunStatus.WAITING_HUMAN and self._all_decisions_answered(conn, run_id):
                # All answered while this executor was leaving: it no longer goes on, and the answer started nobody else.
                conn.execute("UPDATE runs SET status = ?, summary = ? WHERE id = ?",
                             (RunStatus.PAUSED, "Answered while the engine was stopping", run_id))
            conn.execute("DELETE FROM run_execution_locks WHERE run_id = ? AND token = ?", (run_id, token))

    def has_run_executor(self, run_id: str) -> bool:
        with self._connect() as conn:
            self._reap_stale_locks_in_conn(conn)
            return bool(conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone())

    def _live_background_approvals(
        self, conn: sqlite3.Connection, run_id: str | None = None,
    ) -> list[sqlite3.Row]:
        """Resolve approval starts owned by live executors in the caller's transaction."""
        rows = conn.execute(
            "SELECT events.*, locks.token FROM run_background_approvals AS approvals "
            "JOIN run_execution_locks AS locks ON locks.run_id = approvals.run_id "
            "JOIN events ON events.id = approvals.started_event_id AND events.run_id = approvals.run_id "
            "JOIN runs ON runs.id = locks.run_id "
            "WHERE events.kind = 'final_gate_started' AND (? IS NULL OR runs.repo_path = ?) "
            "AND (? IS NULL OR locks.run_id = ?)",
            (self.workspace, self.workspace, run_id, run_id),
        ).fetchall()
        return [row for row in rows if _is_lock_token_alive(row["token"])]

    def _ensure_no_background_approval(self, conn: sqlite3.Connection, run_id: str) -> None:
        if self._live_background_approvals(conn, run_id):
            raise ActiveRunError(f"Run {run_id} is running a background final approval")

    @staticmethod
    def _task_waiting(conn: sqlite3.Connection, run_id: str, task_id: str) -> bool:
        return bool(conn.execute(
            "SELECT 1 FROM run_decisions d JOIN tasks t ON t.run_id=d.run_id "
            "WHERE d.run_id=? AND t.id=? AND d.status='open' AND "
            "(d.task_id=t.id OR (d.task_id IS NULL AND (d.milestone_id IS NULL OR d.milestone_id=t.milestone_id)))",
            (run_id, task_id)).fetchone())

    def has_task_waiting_decision(self, run_id: str, task_id: str) -> bool:
        with self._connect() as conn:
            return self._task_waiting(conn, run_id, task_id)

    def _unanswered(self, conn: sqlite3.Connection, state: NodeState | None) -> Pending | None:
        """The request a person has to answer before the node goes on. A retry or a handback of the node withdraws it."""
        if (state and state.pending and state.pending.kind in ("amendment", "review_wait")
                and not self._cycle_superseded(conn, state.candidate)):
            return state.pending
        return None

    def unanswered_request(self, node: NodeKey) -> Pending | None:
        with self._connect() as conn:
            return self._unanswered(conn, self._repair_state(conn, node))

    def reopen_declined_wait(self, run_id: str, milestone_id: str, task_id: str | None = None, *,
                             verified_review: NodeState | None = None) -> str | None:
        """Re-ask only the last declined decision in this node's current cycle."""
        with self._write_transaction() as conn:
            prior = self._declined_wait(conn, run_id, milestone_id, task_id, verified_review)
            if not prior:
                return None
            self._open_decision_in_conn(
                conn, run_id, "general", milestone_id, task_id, prior["candidate_sha"],
                prompt=prior["prompt"], reason=prior["reason"], details=prior)
            return prior["prompt"]

    def _declined_wait(
        self, conn: sqlite3.Connection, run_id: str, milestone_id: str, task_id: str | None,
        verified_review: NodeState | None = None,
    ) -> dict[str, Any] | None:
        opening = conn.execute(
            "SELECT id,message,payload_json FROM events WHERE run_id=? AND milestone_id=? AND task_id IS ? "
            "AND kind='waiting_human_decision' ORDER BY id DESC LIMIT 1", (run_id, milestone_id, task_id)).fetchone()
        if not opening or self._repair_contract(conn, run_id) != Contract.V1:
            return None
        prior = json.loads(opening["payload_json"])
        reason = prior.get("reason")
        if prior.get("decision_kind") != "general" or not prior.get("decision_id"):
            return None
        if verified_review is not None:
            if task_id or reason != rs.ERROR_UNSATISFIABLE:
                return None
        elif (reason not in ("auth_expired", "budget_exhausted", "unfinished_write")
                or (reason == "budget_exhausted" and not read_snapshot(conn, run_id))):
            return None
        node = NodeKey(run_id, "task" if task_id else "milestone", task_id or milestone_id)
        answer_kind = "review_separation_resolved" if verified_review else "human_decision"
        since = [dict(row) for row in self._query_events_by_kinds(
            conn, run_id, (answer_kind, "failure_retried"),
            columns="id, kind, payload_json", extra_where="id > ?", extra_params=(opening["id"],),
        )]
        answers = (json.loads(row["payload_json"]) for row in since if row["kind"] == answer_kind)
        answer = next((a for a in answers if a.get("decision_id") == prior["decision_id"]), None)
        if node_cycle(since, node) or not answer or answer.get("decision") not in ("reject", "revise"):
            return None
        if verified_review is not None:
            # Abort ended the run but left this review pending. A normal retry must not spend another round.
            if (answer.get("separation_action") != "abort" or answer.get("candidate_sha") != prior["candidate_sha"]
                    or not any(row["kind"] == "failure_retried" for row in since)
                    or self._repair_state(conn, node) != verified_review
                    or not self._matches_review_wait(conn, verified_review, answer)):
                return None
        if reason == "auth_expired":
            state = self._repair_state(conn, node)
            auth = state and state.approval
            if (not auth or auth.purpose != ApprovalPurpose.REVIEW_AUTH or auth.revision != state.revision
                    or auth.decision_id != prior["decision_id"] or auth.candidate != state.candidate
                    or auth.candidate.candidate_sha != prior.get("candidate_sha")
                    or self._cycle_superseded(conn, state.candidate) or not state.pending or state.pending.kind != "review"
                    or prior.get("review_id") != state.pending.request.review_id):
                return None
        return {**prior, "prompt": opening["message"]}

    def try_dispatch_task(self, run_id: str, task_id: str, *, resume_existing: bool = False) -> bool:
        """Order task dispatch against a cross-process stop request."""
        with self._write_transaction() as conn:
            row = conn.execute("SELECT status, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
            if (not row or row["archived_at"] is not None or row["status"] == RunStatus.PAUSED
                or row["status"] in _TERMINAL_RUN_STATUSES
                or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()):
                return False
            # Approval to re-review never grants a fresh worker invocation.
            if self._repair_contract(conn, run_id) == Contract.V1:
                if row["status"] == RunStatus.WAITING_HUMAN:
                    return False
                task = conn.execute("SELECT status FROM tasks WHERE run_id=? AND id=?", (run_id, task_id)).fetchone()
                if (not task or task["status"] in (TaskStatus.PASSED, TaskStatus.FAILED, TaskStatus.WAITING_HUMAN)
                        or self._task_waiting(conn, run_id, task_id)):
                    return False
                repair = self._repair_state(conn, NodeKey(run_id, "task", task_id))
                if not resume_existing and (task["status"] != TaskStatus.PENDING or repair):
                    return False
                if self._unanswered(conn, repair):
                    return False
            updated = conn.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE run_id = ? AND id = ?",
                                   (TaskStatus.RUNNING.value, time.time(), run_id, task_id))
            return updated.rowcount == 1

    def is_stop_requested(self, run_id: str) -> bool:
        with self._connect() as conn:
            return bool(conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone())

    def request_run_stop(self, run_id: str) -> None:
        with self._write_transaction() as conn:
            self._ensure_no_background_approval(conn, run_id)
            self._reap_stale_locks_in_conn(conn)
            row = conn.execute("SELECT status, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise ValueError(f"Run '{run_id}' not found")
            if row["archived_at"] is not None:
                raise RunTerminalError(run_id, "ARCHIVED")
            existing = conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()
            if row["status"] == RunStatus.COMPLETED or (row["status"] == RunStatus.SUPERSEDED and not existing):
                raise RunTerminalError(run_id, row["status"])
            if existing:
                return
            if self._phase_state(conn, run_id).get("limit_pause"):
                raise ActiveRunError("请先调高已触顶的上限，再重新规划")
            has_executor = bool(conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone())
            # Give a just-spawning RUNNING/PLANNING daemon a brief grace window to claim or abort;
            # after that grace expires with no executor lock, allow replan stop to settle cleanly.
            grace_deadline_ms = max(2, int(time.time() * 1000) + _UNTRACKED_EXECUTOR_GRACE_MS)
            executor_state = (
                1 if has_executor else (-grace_deadline_ms if row["status"] in (RunStatus.RUNNING, RunStatus.PLANNING) else 0)
            )
            conn.execute("INSERT INTO run_stop_requests (run_id, had_executor) VALUES (?, ?)", (run_id, executor_state))
            if row["status"] != RunStatus.FAILED:
                conn.execute("UPDATE runs SET status = ?, updated_at = ? WHERE id = ?",
                             (RunStatus.PAUSED.value, time.time(), run_id))

    def _has_unverified_stop_tasks(self, conn: sqlite3.Connection, run_id: str) -> bool:
        """Without an executor, only a proven, still queued re-review is safe to park."""
        busy = ", ".join("?" for _ in _BUSY_TASK_STATUSES)
        tasks = conn.execute(f"SELECT id, status FROM tasks WHERE run_id=? AND status IN ({busy})",
                             (run_id, *_BUSY_TASK_STATUSES))
        for tid, status in tasks:
            if status != TaskStatus.REVIEWING:
                return True
            # Approval writes review_requested and the answer together. Any later
            # dispatch for this task invalidates that evidence, even before settlement.
            pair = self._query_events_by_kinds(
                conn, run_id, ("role_invoked", "review_requested", "human_decision", "auto_approved"),
                columns="kind, payload_json", extra_where="task_id = ?", extra_params=(tid,),
                order="DESC", limit=2,
            ).fetchall()
            if (len(pair) != 2 or pair[0]["kind"] not in ("human_decision", "auto_approved")
                    or pair[1]["kind"] != "review_requested"):
                return True
            try:
                answer, queued = (json.loads(row["payload_json"]) for row in pair)
                state = self._repair_state(conn, NodeKey(run_id, "task", tid))
                if (not state or not state.pending or state.pending.kind != "review"
                        or not state.approval or state.approval.candidate != state.candidate
                        or state.approval.purpose not in (ApprovalPurpose.REVIEW_RETRY, ApprovalPurpose.SCOPE)
                        or self._repair_contract(conn, run_id) != Contract.V1
                        or self._cycle_superseded(conn, state.candidate)):
                    return True
            except (KeyError, TypeError, ValueError):
                return True
            key = dict(candidate_id=state.candidate.candidate_id, decision_id=state.approval.decision_id)
            request = state.pending.request
            requested = dict(key, review_id=request.review_id, review_kind=request.review_kind)
            approved = dict(key, decision="approve", purpose=state.approval.purpose, cycle=state.cycle,
                            candidate_sha=state.candidate.candidate_sha)
            if (not isinstance(queued, dict) or not requested.items() <= queued.items()
                    or not isinstance(answer, dict) or not approved.items() <= answer.items()):
                return True
        return False

    def run_stop_settled(self, run_id: str) -> bool:
        with self._connect() as conn:
            self._reap_stale_locks_in_conn(conn)
            stop = conn.execute("SELECT had_executor FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()
            if not stop or conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone():
                return False
            if self._phase_state(conn, run_id).get("pending"):
                return False
            had_exec = int(stop["had_executor"])
            if had_exec < 0:
                if not _untracked_grace_expired(had_exec):
                    return False
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone():
                    return False
                conn.execute("UPDATE run_stop_requests SET had_executor = 1 WHERE run_id = ?", (run_id,))
                return True
            return bool(had_exec) or not self._has_unverified_stop_tasks(conn, run_id)

    def complete_run_stop(self, run_id: str, sha: str) -> None:
        with self._write_transaction(reap=True) as conn:
            row = conn.execute("SELECT status, summary FROM runs WHERE id = ?", (run_id,)).fetchone()
            stop = conn.execute("SELECT had_executor FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()
            if not row or not stop:
                raise ValueError(f"Run {run_id} has no stop request")
            if row["status"] == RunStatus.SUPERSEDED:
                return
            if conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} still has an executor")
            self._check_phase_limits(conn, run_id, require_settled=True)
            had_exec = int(stop["had_executor"])
            if had_exec < 0:
                if not _untracked_grace_expired(had_exec):
                    raise ActiveRunError(f"Run {run_id} has an unverified executor")
                had_exec = 1
            now = time.time()
            if not had_exec:
                if self._has_unverified_stop_tasks(conn, run_id):
                    raise ActiveRunError(f"Run {run_id} has unverified in-flight tasks")
                # An unstarted review did not cause a sibling's failure.
                conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE run_id=? AND status=?",
                             (TaskStatus.PENDING, now, run_id, TaskStatus.REVIEWING))
            else:
                busy = ", ".join("?" for _ in _BUSY_TASK_STATUSES)
                conn.execute(f"UPDATE tasks SET status = ?, last_error = COALESCE(NULLIF(last_error, ''), ?), updated_at = ? "
                             f"WHERE run_id = ? AND status IN ({busy})",
                             (TaskStatus.FAILED.value, "Stopped for replan", now, run_id,
                              *(s.value for s in _BUSY_TASK_STATUSES)))
            conn.execute("UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND status = ?",
                         (TaskStatus.FAILED.value, now, run_id, TaskStatus.RUNNING.value))
            conn.execute("UPDATE runs SET status = ?, result_sha = ?, summary = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                         (RunStatus.SUPERSEDED.value, sha, row["summary"] or "Stopped for replan", now, now, run_id))
            conn.execute("INSERT INTO events (run_id, kind, actor, message, created_at) VALUES (?, ?, ?, ?, ?)",
                         (run_id, "run_stopped_for_replan", "human", "Stopped for replan", now))

    def abort_run_stop(self, run_id: str, reason: str) -> None:
        """Clear an uncompletable stop request and mark the run FAILED so the repository is not stranded."""
        now = time.time()
        with self._write_transaction() as conn:
            conn.execute("DELETE FROM run_stop_requests WHERE run_id = ?", (run_id,))
            if self._phase_state(conn, run_id).get("limit_pause"):
                return
            conn.execute(
                "UPDATE runs SET status = ?, summary = ?, updated_at = ?, finished_at = COALESCE(finished_at, ?) "
                "WHERE id = ? AND status NOT IN (?, ?)",
                (RunStatus.FAILED.value, reason, now, now, run_id, RunStatus.COMPLETED.value, RunStatus.SUPERSEDED.value),
            )

    @staticmethod
    def _require_gate_events(conn: sqlite3.Connection, facts: ProgressFacts) -> None:
        from . import evidence

        if not facts.gates:
            return
        node = facts.candidate.node
        validation = ValidationRound(facts.candidate, facts.gates.gate_suite_id, facts.commands)
        rows = StateStore._query_events_by_kinds(
            conn, node.run_id, ("gate_started", "gate_receipt"),
            extra_where="task_id = ? OR milestone_id = ?", extra_params=(node.target_id, node.target_id),
        )
        if evidence._index_gate_events(validation, map(dict, rows)).suite != facts.gates:
            raise SchemaValidationError("Gate receipts changed")

    @staticmethod
    def _require_review_call(conn: sqlite3.Connection, state: NodeState, mid: str) -> None:
        """Join the accepted PASS to its own metered, independently dispatched review."""
        if not state.review_required and not state.reviews:
            return
        review = state.reviews[-1].review
        request = review.request
        node = state.node
        task = node.node_kind == "task"
        purpose = ("milestone_review" if not task else
                   "task_scope_review" if request.review_kind == "task_scope_review" else "task_review")
        wanted = dict(node_kind=node.node_kind, target_id=node.target_id, cycle=state.cycle,
                      candidate_id=state.candidate.candidate_id, review_id=request.review_id,
                      review_kind=request.review_kind, correction=request.correction, artifact_key=review.artifact_key)
        records = []
        for row in StateStore._query_events_by_kinds(
            conn, node.run_id, ("role_invoked", "role_completed", "review_issues_updated"),
            columns="kind, milestone_id, task_id, payload_json",
            extra_where="task_id IS ?", extra_params=(node.target_id if task else None,),
        ):
            payload = json.loads(row["payload_json"])
            if not all(payload.get(k) == v for k, v in wanted.items()):
                continue
            if row["milestone_id"] != (None if task and row["kind"] == "review_issues_updated" else mid):
                raise SchemaValidationError("Review call belongs to another milestone")
            records.append((row["kind"], payload))
        if not task:
            events = [dict(row) for row in conn.execute(
                "SELECT * FROM events WHERE run_id=? AND milestone_id=? AND kind='manual_handoff_returned' ORDER BY id",
                (node.run_id, mid))]
            required = {o["id"] for o in handoff_reviews(events, mid)}
            if required != {check.id for check in review.handoff_checks} or len(required) != len(review.handoff_checks):
                raise SchemaValidationError("Missing handoff review evidence")
            refs = {r.id for r in request.evidence}
            for check in review.handoff_checks:
                if check.result != "resolved" or not check.evidence.strip() or not check.refs or not refs.issuperset(check.refs):
                    raise SchemaValidationError("Unconfirmed handoff criterion")
        if not review.artifact_key or [kind for kind, _ in records] != [
                "role_invoked", "role_completed", "review_issues_updated"]:
            raise SchemaValidationError("Missing or ambiguous review evidence")
        start, end, accepted = (p for _, p in records)
        role = start.get("role")
        call_id = start.get("call_id")
        if (not role or role in ("critical_executor", "bulk_worker", "tactical_planner")
                or state.duty.original_role and role != state.duty.original_role
                or not call_id or start.get("purpose") != purpose
                or start.get("candidate_sha") != state.candidate.candidate_sha
                or start.get("tree_sha") != state.candidate.tree_sha
                or start.get("base_sha") != state.candidate.base_sha
                or f"{start.get('provider')}:{start.get('model')}" != review.reviewer
                or any(end.get(k) != v for k, v in start.items())
                or end.get("status") != "ok" or end.get("exit_code") != 0
                or accepted.get("operation_id") != "review-result/" + call_id
                or accepted.get("verdict") != "PASS"):
            raise SchemaValidationError("Review call and accepted result disagree")

    def _scope_policy_event(self, conn: sqlite3.Connection, state: NodeState, mid: str) -> int | None:
        if not state.reviews or state.reviews[-1].review.request.review_kind != "task_scope_review":
            return None
        rid, task = state.node.run_id, state.node.target_id
        policy = self._latest_approval_policy_in_conn(conn, rid)
        row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND task_id=? AND milestone_id=? "
                           "AND kind='task_scope_review_requested' ORDER BY id DESC LIMIT 1", (rid, task, mid)).fetchone()
        payload = json.loads(row[0]) if row else {}
        gate = conn.execute("SELECT gate_commands_json FROM milestones WHERE run_id=? AND id=?", (rid, mid)).fetchone()
        children = conn.execute("SELECT spec_json FROM tasks WHERE run_id=? AND milestone_id=? AND id<>?",
                                (rid, mid, task))
        if (not policy or policy.event_id != payload.get("policy_event_id")
                or "task_scope_amendment" in policy.policy.gates
                or payload.get("candidate") != asdict(state.candidate)
                or payload.get("review_id") != state.reviews[-1].review.request.review_id
                or not any(command.strip() for command in json.loads(gate[0]))
                or any(task in json.loads(child[0]).get("depends_on", []) for child in children)):
            raise SchemaValidationError("Stale or unverified scope policy")
        return policy.event_id

    @staticmethod
    def _require_handoff_proof(conn: sqlite3.Connection, repo: Path, task: sqlite3.Row, state: NodeState,
                               obligation: dict, command: str) -> None:
        from . import git_ops

        rid, tid, mid = task["run_id"], task["id"], task["milestone_id"]
        spec = json.loads(task["spec_json"])
        persisted = StateStore._repair_state(conn, NodeKey(rid, "task", tid))
        needs_review = bool(spec.get("reviewer_role") or task["escalated"] or obligation["issue_ids"]
                            or task["last_review_json"])
        candidate = state.candidate
        if (state.node != NodeKey(rid, "task", tid) or state.merge_intent
                or (not command and not state.review_required) or (command or "") != (spec.get("verify_cmd") or "") or mid != obligation["milestone_id"]
                or state.cycle != obligation["retry_event_id"] or candidate.candidate_sha != obligation["handoff_sha"]
                or candidate.base_sha != obligation["baseline_sha"] or StateStore._cycle_superseded(conn, candidate)
                or (needs_review and not state.review_required)
                or persisted != (state if state.review_required else None)):
            raise SchemaValidationError("Changed handoff identity or missing review duty")
        branch = conn.execute("SELECT branch_name FROM milestones WHERE run_id=? AND id=?", (rid, mid)).fetchone()
        if (not branch or not branch[0] or git_ops._run_git(repo, [
                "merge-base", "--is-ancestor", candidate.candidate_sha, "refs/heads/" + branch[0]], check=False).returncode):
            raise SchemaValidationError("Handed-back commit is no longer in the milestone")
        git_ops.check_candidate_ref(repo, candidate)
        facts = ProgressFacts(candidate, (command,) if command else (), state.gate_suite, (), ())
        require_progress(state, MergePath.TASK, facts)
        StateStore._require_gate_events(conn, facts)
        StateStore._require_review_call(conn, state, mid)

    @staticmethod
    def _handoff_verified(conn: sqlite3.Connection, rid: str, mid: str, task_id: str, repo: Path) -> bool:
        """Revalidate the original, candidate-bound handoff proof whenever delivery advances."""
        passed = conn.execute("SELECT id,payload_json FROM events WHERE run_id=? AND milestone_id=? AND task_id=? "
                              "AND kind='task_passed' ORDER BY id DESC LIMIT 1", (rid, mid, task_id)).fetchone()
        receipt = json.loads(passed["payload_json"]) if passed else {}
        if not receipt.get("handoff_verified"):
            return False
        events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE run_id=? AND id<? ORDER BY id",
                                                (rid, passed["id"]))]
        obligation = handoff_verification(events, task_id)
        task = conn.execute("SELECT * FROM tasks WHERE run_id=? AND id=?", (rid, task_id)).fetchone()
        state = StateStore._repair_state(conn, NodeKey(rid, "task", task_id))
        if not state and receipt.get("lean_proof"):
            state = decode_state(json.dumps(receipt["lean_proof"]))
        if (not obligation or not task or not state or state.candidate.candidate_id != receipt.get("candidate_id")
                or task["status"] != TaskStatus.PASSED or obligation["handoff_sha"] != receipt.get("handoff_sha")
                or obligation["retry_event_id"] != receipt.get("retry_event_id")
                or obligation["baseline_sha"] != receipt.get("baseline_sha") or obligation["paths"] != receipt.get("paths")):
            raise SchemaValidationError("Invalid handoff verification evidence")
        StateStore._require_handoff_proof(conn, repo, task, state, obligation, receipt.get("verify_cmd"))
        return True

    def _require_completed_tasks(self, conn: sqlite3.Connection, rid: str, mid: str) -> None:
        from . import git_ops

        repo = Path(self._find_run_row(conn, rid)["repo_path"])
        rows = conn.execute("SELECT id,status,spec_json,escalated FROM tasks WHERE run_id=? AND milestone_id=?",
                            (rid, mid))
        for task in rows:
            child = self._repair_state(conn, NodeKey(rid, "task", task["id"]))
            spec = json.loads(task["spec_json"])
            if task["status"] != TaskStatus.PASSED:
                raise SchemaValidationError("Unfinished milestone tasks")
            if self._handoff_verified(conn, rid, mid, task["id"], repo):
                continue
            prepared = None
            if not child:
                if task["escalated"] or spec.get("reviewer_role"):
                    raise SchemaValidationError("Missing required child review")
                prepared = conn.execute("SELECT payload_json,id FROM events WHERE run_id=? AND milestone_id=? "
                                        "AND task_id=? AND kind='task_merge_prepared' ORDER BY id DESC LIMIT 1",
                                        (rid, mid, task["id"])).fetchone()
                if not prepared:
                    raise SchemaValidationError("Missing child merge preparation")
                child = decode_state(prepared[0])
                if child.node != NodeKey(rid, "task", task["id"]) or child.review_required:
                    raise SchemaValidationError("Invalid child merge preparation")
            if (not child.merge_intent or child.merge_intent.path != MergePath.TASK
                    or child.merge_intent.candidate != child.candidate):
                raise SchemaValidationError("Missing child delivery")
            command = spec.get("verify_cmd")
            facts = ProgressFacts(child.candidate, (command,) if command else (), child.gate_suite,
                                  (), (), child.candidate)
            require_progress(child, MergePath.TASK, facts)
            self._require_gate_events(conn, facts)
            self._require_review_call(conn, child, mid)
            self._require_merge_destination(conn, rid, mid, child.merge_intent)
            passed = conn.execute("SELECT id,payload_json FROM events WHERE run_id=? AND milestone_id=? "
                                  "AND task_id=? AND kind='task_passed' ORDER BY id DESC LIMIT 1",
                                  (rid, mid, task["id"])).fetchone()
            if not passed or prepared and prepared["id"] >= passed["id"]:
                raise SchemaValidationError("Missing task completion")
            completion = json.loads(passed["payload_json"])
            proof = git_ops.read_merge_facts(repo, child.merge_intent, allow_descendant=True)
            if (not proof or completion.get("cycle") != child.cycle or completion.get("commit_sha") != proof.result_sha
                    or completion.get("merge_base_sha") != child.merge_intent.target_before
                    or completion.get("candidate_id") != child.candidate.candidate_id):
                raise SchemaValidationError("Invalid child merge evidence")

    def _require_final_delivery(self, conn: sqlite3.Connection, run_id: str, sha: str | None) -> None:
        from . import git_ops

        if self._repair_contract(conn, run_id) != Contract.V1:
            return
        if not sha or self._list_open_decisions_in_conn(conn, run_id):
            raise SchemaValidationError("Missing result or outstanding decisions")
        rows = conn.execute("SELECT id,status,gate_commands_json FROM milestones WHERE run_id=?", (run_id,))
        deliveries = {}
        for row in rows:
            mid = row["id"]
            state = self._repair_state(conn, NodeKey(run_id, "milestone", mid))
            if (row["status"] != TaskStatus.PASSED or self._open_scope_deferrals_in_conn(conn, run_id, mid)
                    or not state or not state.merge_intent or state.merge_intent.path != MergePath.DELIVERY
                    or state.merge_intent.candidate != state.candidate):
                raise SchemaValidationError("Incomplete milestone delivery")
            confirmed = state.reviews[-1].review.resolved_deferral_ids if state.reviews else ()
            facts = ProgressFacts(state.candidate, tuple(json.loads(row["gate_commands_json"])),
                                  state.gate_suite, (), confirmed, state.candidate)
            require_progress(state, MergePath.DELIVERY, facts)
            self._require_gate_events(conn, facts)
            self._require_review_call(conn, state, mid)
            self._require_completed_tasks(conn, run_id, mid)
            self._require_merge_destination(conn, run_id, mid, state.merge_intent)
            deliveries[mid] = state.merge_intent
        last = conn.execute("SELECT milestone_id,payload_json FROM events WHERE run_id=? AND kind='milestone_passed' "
                            "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
        if not last or last["milestone_id"] not in deliveries or json.loads(last["payload_json"]).get("result_sha") != sha:
            raise SchemaValidationError("Missing final delivery checkpoint")
        run = self._find_run_row(conn, run_id)
        intent = deliveries[last["milestone_id"]]
        if run["start_sha"] and intent.target_ref != "refs/heads/baton/runs/" + run_id:
            raise SchemaValidationError("Wrong run branch")
        proof = git_ops.read_merge_facts(Path(run["repo_path"]), intent)
        if not proof or proof.target_sha != sha:
            raise SchemaValidationError("Final result changed")

    def require_final_delivery(self, run_id: str, sha: str | None) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            self._require_final_delivery(conn, run_id, sha)

    def mark_run_ready(self, run_id: str, sha: str | None, summary: str) -> bool:
        with self._write_transaction() as conn:
            self._require_final_delivery(conn, run_id, sha)
            updated = conn.execute(
                "UPDATE runs SET status = ?, result_sha = ?, summary = ?, updated_at = ? "
                "WHERE id = ? AND status NOT IN (?, ?, ?, ?) "
                "AND NOT EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = ?)",
                (RunStatus.READY_FOR_FINAL_GATE.value, sha, summary, time.time(), run_id,
                 RunStatus.PAUSED.value, *(s.value for s in _TERMINAL_RUN_STATUSES), run_id),
            )
            return updated.rowcount == 1

    def _find_run_row(self, conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM runs WHERE id = ? AND (? IS NULL OR repo_path = ?)",
                            (run_id, self.workspace, self.workspace)).fetchone()

    def _reap_stale_locks_safely(self, conn: sqlite3.Connection) -> None:
        """Reap dead executor locks on read paths without failing read-only connections."""
        try:
            self._reap_stale_locks_in_conn(conn)
        except sqlite3.OperationalError:
            conn.rollback()

    def get_run(self, run_id: str, *, recover_stale: bool = True) -> dict[str, Any] | None:
        with self._connect() as conn:
            if recover_stale:
                self._reap_stale_locks_safely(conn)
            row = self._find_run_row(conn, run_id)
            return dict(row) if row else None

    def get_run_snapshot_data(self, run_id: str, *, recover_stale: bool = True) -> dict[str, Any] | None:
        """Read run, events, milestones, tasks, decision state, and quotas in one atomic snapshot."""
        with self._connect() as conn:
            if recover_stale:
                self._reap_stale_locks_safely(conn)
                conn.commit()
            conn.execute("BEGIN")
            row = self._find_run_row(conn, run_id)
            if row is None:
                return None
            events = [dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id ASC", (run_id,)
            ).fetchall()]
            milestones = [dict(r) for r in conn.execute(
                "SELECT * FROM milestones WHERE run_id = ? ORDER BY idx ASC", (run_id,)
            ).fetchall()]
            tasks = [dict(r) for r in conn.execute(
                "SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at ASC, id ASC", (run_id,)
            ).fetchall()]
            decision_state = self._decision_state(
                row,
                self._latest_approval_policy_in_conn(conn, run_id),
                self._list_open_decisions_in_conn(conn, run_id),
            )
            quotas = self._get_all_quotas_in_conn(conn)
            return {
                "run": dict(row),
                "events": events,
                "milestones": milestones,
                "tasks": tasks,
                "decision_state": decision_state,
                "quotas": quotas,
            }

    def get_battle_report_data(self, run_id: str) -> dict[str, Any] | None:
        """Read all data required for ``generate_battle_report`` in one SQLite snapshot."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = self._find_run_row(conn, run_id)
            if row is None:
                return None
            milestones = [dict(r) for r in conn.execute(
                "SELECT * FROM milestones WHERE run_id = ? ORDER BY idx ASC", (run_id,)
            ).fetchall()]
            tasks = [dict(r) for r in conn.execute(
                "SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at ASC, id ASC", (run_id,)
            ).fetchall()]
            events = [dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id ASC", (run_id,)
            ).fetchall()]
            repair_contract = self._repair_contract(conn, run_id)
            repair_states = self._list_repair_states_in_conn(conn, run_id)
            sep_row = conn.execute(
                "SELECT policy, snapshot_json FROM run_review_separation WHERE run_id=?", (run_id,)
            ).fetchone()
            review_separation = (
                ("relaxed", rs.snapshot_from_dict(None))
                if sep_row is None
                else (sep_row[0], rs.snapshot_from_dict(json.loads(sep_row[1])))
            )
            return {
                "run": dict(row),
                "milestones": milestones,
                "tasks": tasks,
                "events": events,
                "repair_contract": repair_contract,
                "repair_states": repair_states,
                "review_separation": review_separation,
            }

    def failure_snapshot(self, run_id: str) -> FailureSnapshot:
        """Read one failure epoch and release SQLite before inspecting artifacts or building prompts."""
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            conn.commit()  # Release any writer lock taken by recovery before reading the event history.
            conn.execute("BEGIN")
            row = self._find_run_row(conn, run_id)
            if row is None:
                raise ValueError(f"Run '{run_id}' not found")
            events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))]
            tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY created_at,id", (run_id,))]
            milestones = [dict(r) for r in conn.execute("SELECT * FROM milestones WHERE run_id=? ORDER BY idx", (run_id,))]
            reviews = None
            if self._repair_contract(conn, run_id) == Contract.V1:
                reviews = {}
                for kind, nodes in (("task", tasks), ("milestone", milestones)):
                    for node in nodes:
                        if node["status"] == TaskStatus.FAILED.value:
                            key = NodeKey(run_id, kind, node["id"])
                            reviews[key] = self._repair_state(conn, key)
            return FailureSnapshot(dict(row), events, tasks, milestones, reviews)

    def set_run_lineage(
        self, run_id: str, *, parent_run_id: str | None, base_ref: str | None, start_sha: str | None,
    ) -> None:
        """Record the parent and starting base for an existing run."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET parent_run_id = ?, base_ref = ?, start_sha = ?, updated_at = ? WHERE id = ?",
                (parent_run_id, base_ref, start_sha, time.time(), run_id),
            )

    def set_run_result_sha(self, run_id: str, sha: str) -> None:
        """Record the result commit for an existing run."""
        with self._connect() as conn:
            conn.execute("UPDATE runs SET result_sha = ?, updated_at = ? WHERE id = ?", (sha, time.time(), run_id))

    def mark_run_superseded(self, run_id: str) -> None:
        """Supersede an active run; repeated calls on a superseded run are a no-op."""
        self.update_run_status(run_id, RunStatus.SUPERSEDED)

    def archive_run(self, run_id: str, *, reason: str | None = None, actor: str = "human") -> dict[str, Any]:
        """Archive a settled/blocked run without deleting worktrees or losing audit history."""
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None
        with self._write_transaction(reap=True) as conn:
            row = self._find_run_row(conn, run_id)
            if row is None:
                raise ValueError(f"Run '{run_id}' not found")
            if row["archived_at"] is not None:
                return dict(row)
            self._ensure_no_background_approval(conn, run_id)
            if self._executor_or_stop_pending(conn, run_id):
                raise ActiveRunError(f"Run {run_id} is stopping or still has an executor")
            if self._phase_state(conn, run_id).get("pending"):
                raise ActiveRunError(f"Run {run_id} has unsettled calls")
            status = row["status"]
            if status in (RunStatus.RUNNING.value, RunStatus.PLANNING.value, RunStatus.PENDING.value):
                raise ActiveRunError(f"Run {run_id} must be paused before archiving")
            if status not in (s.value for s in _ARCHIVEABLE_RUN_STATUSES):
                raise RunTerminalError(run_id, status)
            now = time.time()
            conn.execute(
                "UPDATE runs SET archived_at = ?, archive_reason = ?, updated_at = ? WHERE id = ?",
                (now, clean_reason, now, run_id),
            )
            # A pause can update the run without writing an event. Preserve its time before changing visibility.
            payload = {"previous_updated_at": row["updated_at"]}
            if clean_reason:
                payload["reason"] = clean_reason
            self._log_event_in_conn(
                conn, run_id, "run_archived", actor=actor,
                message=clean_reason or "Run archived", payload=payload,
            )
            updated = self._find_run_row(conn, run_id)
            assert updated is not None
            return dict(updated)

    @staticmethod
    def _run_repair_states(conn: sqlite3.Connection, run_id: str) -> list[NodeState]:
        rows = conn.execute(
            "SELECT node_kind, target_id, revision, state_json FROM review_repair_state WHERE run_id=? "
            "ORDER BY node_kind, target_id",
            (run_id,),
        ).fetchall()
        states: list[NodeState] = []
        for row in rows:
            node = NodeKey(run_id, row["node_kind"], row["target_id"])
            state = decode_state(row["state_json"])
            if state.node != node or state.revision != row["revision"]:
                raise SchemaValidationError("Inconsistent repair state")
            states.append(state)
        for event in conn.execute("SELECT task_id,payload_json FROM events "
                                  "WHERE run_id=? AND kind='task_merge_prepared' ORDER BY id", (run_id,)):
            prepared = decode_state(event["payload_json"])
            if prepared.node != NodeKey(run_id, "task", event["task_id"]) or prepared.review_required:
                raise SchemaValidationError("Invalid archived task preparation")
            states.append(prepared)
        for event in conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='task_passed'", (run_id,)):
            raw = json.loads(event[0])
            if raw.get("handoff_verified") and raw.get("lean_proof"):
                states.append(decode_state(json.dumps(raw["lean_proof"])))
        return states

    def unarchive_run(self, run_id: str, *, actor: str = "human") -> dict[str, Any]:
        """Restore visibility if no active run conflicts. Recovery stays a separate explicit action.

        Every current candidate must still be reachable through its exact ref. A missing or
        moved ref keeps the run archived and is reported; no branch head stands in for it.
        """
        from . import git_ops

        with self._connect() as conn:
            conn.execute("BEGIN")
            row = self._find_run_row(conn, run_id)
            states = self._run_repair_states(conn, run_id) if row and row["archived_at"] is not None else []
        for state in states:
            current = (state.candidate, state.merge_intent.candidate if state.merge_intent else None)
            for candidate in dict.fromkeys(c for c in current if c):
                git_ops.check_candidate_ref(Path(row["repo_path"]), candidate)
        with self._write_transaction(reap=True) as conn:
            row = self._find_run_row(conn, run_id)
            if row is None:
                raise ValueError(f"Run '{run_id}' not found")
            if row["archived_at"] is None:
                return dict(row)
            if self._run_repair_states(conn, run_id) != states:
                raise ActiveRunError(f"Repair state of run {run_id} changed while unarchiving")
            self._repair_contract(conn, run_id)
            if row["status"] == RunStatus.FAILED or row["status"] in _ACTIVE_RUN_STATUSES:
                conflict = self._conflicting_run(conn, row)
                if conflict:
                    raise ActiveRunError(f"Repository already has active run {conflict}")
            now = time.time()
            conn.execute(
                "UPDATE runs SET archived_at = NULL, archive_reason = NULL, updated_at = ? WHERE id = ?",
                (now, run_id),
            )
            self._log_event_in_conn(
                conn, run_id, "run_unarchived", actor=actor, message="Run unarchived",
                payload={"previous_updated_at": row["updated_at"]},
            )
            # Older archives could receive a final diagnosis receipt without recording its limit pause.
            self._settle_phase(conn, run_id)
            updated = self._find_run_row(conn, run_id)
            assert updated is not None
            return dict(updated)

    def release_candidate_refs(self, run_id: str, *, purge: bool = False) -> dict[str, list[str]]:
        """Permanently release this run's candidate refs by exact name and expected commit.

        Without ``purge`` only a COMPLETED or SUPERSEDED run without an unfinished child run
        qualifies. FAILED stays retryable and archived runs stay recoverable. Missing or
        moved refs are only reported, never deleted or replaced.
        """
        from . import git_ops

        settled = (RunStatus.COMPLETED.value, RunStatus.SUPERSEDED.value)
        with self._connect() as conn:
            conn.execute("BEGIN")
            run = self._find_run_row(conn, run_id)
            if run is None:
                raise ValueError(f"Run '{run_id}' not found")
            if self._executor_or_stop_pending(conn, run_id):
                raise ActiveRunError(f"Run {run_id} still has an executor or a pending stop")
            if not purge:
                if run["status"] not in settled:
                    raise ActiveRunError(f"Run {run_id} is {run['status']} and may still be recovered")
                child = conn.execute(
                    "SELECT id FROM runs WHERE parent_run_id=? AND status NOT IN (?, ?) ORDER BY id LIMIT 1",
                    (run_id, *settled)).fetchone()
                if child:
                    raise ActiveRunError(f"Child run {child[0]} still depends on run {run_id}")
            candidates = {candidate_ref(c): c for state in self._run_repair_states(conn, run_id)
                          for c in registered_candidates(state)}
        report: dict[str, list[str]] = {"released": [], "missing": [], "moved": []}
        for ref, candidate in candidates.items():
            report[git_ops.release_candidate_ref(Path(run["repo_path"]), candidate)].append(ref)
        self.log_event(run_id, "candidate_refs_released", actor="human" if purge else "engine",
                       payload={"purge": purge, **{k: len(v) for k, v in report.items()}})
        return report

    def get_run_by_launch_request_id(self, request_id: str) -> dict[str, Any] | None:
        """Look up the run claimed by a non-null launch request ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE launch_request_id = ?", (request_id,)).fetchone()
            return dict(row) if row else None

    def get_active_run(self) -> dict[str, Any] | None:
        """Return the newest nonterminal run in this store, including one awaiting sign-off."""
        placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
        statuses = tuple(status.value for status in _ACTIVE_RUN_STATUSES)
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            if self.workspace is None:
                row = conn.execute(
                    f"SELECT * FROM runs WHERE archived_at IS NULL AND status IN ({placeholders}) "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    statuses,
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT * FROM runs WHERE repo_path = ? AND archived_at IS NULL AND status IN ({placeholders}) "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (self.workspace, *statuses),
                ).fetchone()
            return dict(row) if row else None

    def get_run_lineage_chain(
        self, run_id: str, *, conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return root-to-run rows; report broken parent links or cycles rather than truncating."""
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        current = run_id
        with self._connect() if conn is None else nullcontext(conn) as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN")  # Keep the chain in one consistent read snapshot.
            while current is not None:
                if current in visited:
                    raise ValueError(f"Run lineage cycle at {current}")
                visited.add(current)
                row = self._find_run_row(conn, current)
                if row is None:
                    if not chain:
                        return []
                    raise ValueError(f"Run lineage has missing parent {current}")
                item = dict(row)
                if chain and item["repo_path"] != chain[0]["repo_path"]:
                    raise ValueError("Run lineage crosses repository boundaries")
                chain.append(item)
                current = item["parent_run_id"]
        chain.reverse()
        return chain

    def get_latest_run(self) -> dict[str, Any] | None:
        rows = self.list_runs(limit=1)
        return rows[0] if rows else None

    def get_stream_probe(
        self,
        expected_run_id: str | None,
        expected_last_event_id: int | None | object = _UNSET,
    ) -> dict[str, Any]:
        """Probe latest run, tail event ID, and live state in one SQLite connection."""
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            if self.workspace is None:
                row = conn.execute(
                    "SELECT id, status, updated_at FROM runs ORDER BY created_at DESC, rowid DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id, status, updated_at FROM runs WHERE repo_path = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (self.workspace,),
                ).fetchone()
            if row is None:
                return {"run": None, "last_event_id": None, "milestones": [], "tasks": [], "quotas": []}
            run = dict(row)
            run_id = run["id"]
            if run_id != expected_run_id:
                return {"run": run, "last_event_id": None, "milestones": [], "tasks": [], "quotas": []}
            last_id = conn.execute(
                "SELECT MAX(id) FROM events WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            if expected_last_event_id is not _UNSET and last_id != expected_last_event_id:
                return {"run": run, "last_event_id": last_id, "milestones": [], "tasks": [], "quotas": []}
            milestones = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, status FROM milestones WHERE run_id = ? ORDER BY idx ASC", (run_id,)
                ).fetchall()
            ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, status, attempts, current_role FROM tasks "
                    "WHERE run_id = ? ORDER BY created_at ASC, id ASC",
                    (run_id,),
                ).fetchall()
            ]
            now = time.time()
            quotas = []
            for r in conn.execute(
                "SELECT provider, cooldown_until, cooldown_hits, reset_at, quota_kind "
                "FROM provider_quotas ORDER BY provider ASC"
            ).fetchall():
                item = dict(r)
                item["remaining_sec"] = max(0.0, float(item["cooldown_until"]) - now)
                item.setdefault("reset_at", 0.0)
                item.setdefault("quota_kind", "")
                quotas.append(item)
            return {
                "run": run,
                "last_event_id": last_id,
                "milestones": milestones,
                "tasks": tasks,
                "quotas": quotas,
            }

    def get_last_activity_ts(self, run: Mapping[str, Any]) -> float:
        """Return the last non-visibility activity timestamp for a run without loading all events."""
        run_id = str(run["id"])
        created_at = float(run["created_at"])
        updated_at = float(run.get("updated_at") or created_at)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(created_at) FROM events "
                "WHERE run_id = ? AND kind NOT IN ('run_archived', 'run_unarchived')",
                (run_id,),
            ).fetchone()
            latest = float(row[0]) if row and row[0] is not None else created_at
            for event in conn.execute(
                "SELECT kind, created_at, payload_json FROM events WHERE run_id = ? ORDER BY id DESC",
                (run_id,),
            ):
                if event["kind"] not in _VISIBILITY_EVENT_KINDS or float(event["created_at"]) != updated_at:
                    break
                updated_at = _parse_previous_updated_at(event["payload_json"]) or created_at
        return max(updated_at, latest)

    @staticmethod
    def _last_activity_timestamps_in_conn(
        conn: sqlite3.Connection, runs: Sequence[Mapping[str, Any]],
    ) -> dict[str, float]:
        by_id: dict[str, Mapping[str, Any]] = {}
        for run in runs:
            by_id.setdefault(str(run["id"]), run)
        if not by_id:
            return {}
        unique_ids = tuple(by_id.keys())
        placeholders = ", ".join("?" for _ in unique_ids)
        latest_by_run: dict[str, tuple[float | None, int | None]] = {}
        vis_by_run: dict[str, list[sqlite3.Row]] = {}
        for row in conn.execute(
            f"SELECT run_id, MAX(created_at) AS max_ts, MAX(id) AS max_id FROM events "
            f"WHERE run_id IN ({placeholders}) AND kind NOT IN ('run_archived', 'run_unarchived') "
            "GROUP BY run_id",
            unique_ids,
        ):
            latest_by_run[str(row["run_id"])] = (
                float(row["max_ts"]) if row["max_ts"] is not None else None,
                int(row["max_id"]) if row["max_id"] is not None else None,
            )
        for row in conn.execute(
            f"SELECT run_id, id, created_at, payload_json FROM events "
            f"WHERE run_id IN ({placeholders}) AND kind IN ('run_archived', 'run_unarchived') "
            "ORDER BY run_id, id DESC",
            unique_ids,
        ):
            vis_by_run.setdefault(str(row["run_id"]), []).append(row)
        result: dict[str, float] = {}
        for rid, run in by_id.items():
            created_at = float(run["created_at"])
            updated_at = float(run.get("updated_at") or created_at)
            max_ts, max_id = latest_by_run.get(rid, (None, None))
            latest = max_ts if max_ts is not None else created_at
            for event in vis_by_run.get(rid, ()):
                if (max_id is not None and int(event["id"]) <= max_id) or float(event["created_at"]) != updated_at:
                    break
                updated_at = _parse_previous_updated_at(event["payload_json"]) or created_at
            result[rid] = max(updated_at, latest)
        return result

    def get_last_activity_timestamps(self, runs: Sequence[Mapping[str, Any]]) -> dict[str, float]:
        """Return the last non-visibility activity timestamp for multiple runs in one connection."""
        if not runs:
            return {}
        with self._connect() as conn:
            return self._last_activity_timestamps_in_conn(conn, runs)

    def _list_runs_in_conn(self, conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
        if self.workspace is None:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM runs WHERE repo_path = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (self.workspace, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            return self._list_runs_in_conn(conn, limit)

    def get_runs_list_data(self, limit: int = 20) -> dict[str, Any]:
        """Read runs, progress counts, decision states, last activities, and waiting payloads in one connection."""
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            conn.commit()
            conn.execute("BEGIN")
            runs = self._list_runs_in_conn(conn, limit)
            if not runs:
                return {
                    "runs": [],
                    "progress": {},
                    "decision_states": {},
                    "last_activities": {},
                    "waiting_payloads": {},
                }
            run_ids = tuple(str(r["id"]) for r in runs)
            progress = self._run_progress_counts_in_conn(conn, run_ids)
            runs_by_id = {str(r["id"]): r for r in runs}
            decision_states = self._decision_states_in_conn(conn, runs_by_id)
            activity_runs = [
                r for r in runs if r.get("finished_at") is None and r.get("status") not in ("RUNNING", "PLANNING")
            ]
            last_activities = self._last_activity_timestamps_in_conn(conn, activity_runs)
            waiting_run_ids = tuple(rid for rid, st in decision_states.items() if st["open_decisions"])
            waiting_payloads = self._waiting_payloads_by_run_in_conn(conn, waiting_run_ids)
            return {
                "runs": runs,
                "progress": progress,
                "decision_states": decision_states,
                "last_activities": last_activities,
                "waiting_payloads": waiting_payloads,
            }

    def get_briefing_batch_data(
        self,
        *,
        limit: int = 20,
        after_event_id: int | None = None,
        include_inbox: bool = True,
        skip_full_event_run_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Batch-read all inbox and briefing tables in one SQLite snapshot."""
        with self._connect() as conn:
            self._reap_stale_locks_safely(conn)
            conn.commit()
            conn.execute("BEGIN")
            runs = self._list_runs_in_conn(conn, limit)
            if not runs:
                return {
                    "runs": [],
                    "events_after": [],
                    "milestones_by_run": {},
                    "tasks_by_run": {},
                    "events_by_run": {},
                    "open_decisions_by_run": {},
                    "waiting_payloads_by_run": {},
                    "policies_by_run": {},
                }
            run_ids = tuple(str(r["id"]) for r in runs)
            archived_ids = {str(r["id"]) for r in runs if r.get("archived_at") is not None}
            inbox_run_ids = (
                tuple(
                    str(r["id"])
                    for r in runs
                    if r.get("archived_at") is None
                    and str(r.get("status") or "").upper() not in {"SUPERSEDED", "COMPLETED", "PENDING"}
                )
                if include_inbox
                else ()
            )
            events_after: list[dict[str, Any]] = []
            events_by_run: dict[str, list[dict[str, Any]]] = {}

            if after_event_id is not None:
                all_ph = ", ".join("?" for _ in run_ids)
                if after_event_id == 0:
                    all_rows = [
                        dict(r)
                        for r in conn.execute(
                            f"SELECT * FROM events WHERE run_id IN ({all_ph}) ORDER BY id ASC",
                            run_ids,
                        ).fetchall()
                    ]
                    inbox_set = set(inbox_run_ids)
                    for rid in inbox_run_ids:
                        events_by_run[rid] = []
                    for ev in all_rows:
                        if int(ev["id"]) > 0:
                            events_after.append(ev)
                        rid = str(ev["run_id"])
                        if rid in inbox_set:
                            events_by_run[rid].append(ev)
                else:
                    events_after = [
                        dict(r)
                        for r in conn.execute(
                            f"SELECT * FROM events WHERE id > ? AND run_id IN ({all_ph}) ORDER BY id ASC",
                            (after_event_id, *run_ids),
                        ).fetchall()
                    ]
                    skip_set = set(skip_full_event_run_ids)
                    need_full = list(inbox_run_ids)
                    seen_full = set(inbox_run_ids)
                    for ev in events_after:
                        rid = str(ev["run_id"])
                        if rid not in seen_full and rid not in archived_ids and rid not in skip_set:
                            seen_full.add(rid)
                            need_full.append(rid)
                    if need_full:
                        full_ph = ", ".join("?" for _ in need_full)
                        for rid in need_full:
                            events_by_run[rid] = []
                        for row in conn.execute(
                            f"SELECT * FROM events WHERE run_id IN ({full_ph}) ORDER BY id ASC",
                            tuple(need_full),
                        ).fetchall():
                            events_by_run[str(row["run_id"])].append(dict(row))
            elif inbox_run_ids:
                inbox_ph = ", ".join("?" for _ in inbox_run_ids)
                for rid in inbox_run_ids:
                    events_by_run[rid] = []
                for row in conn.execute(
                    f"SELECT * FROM events WHERE run_id IN ({inbox_ph}) ORDER BY id ASC",
                    inbox_run_ids,
                ).fetchall():
                    events_by_run[str(row["run_id"])].append(dict(row))

            milestones_by_run: dict[str, list[dict[str, Any]]] = {rid: [] for rid in inbox_run_ids}
            tasks_by_run: dict[str, list[dict[str, Any]]] = {rid: [] for rid in inbox_run_ids}
            open_decisions_by_run: dict[str, list[RunDecision]] = {rid: [] for rid in inbox_run_ids}
            waiting_payloads_by_run: dict[str, dict[str, dict[str, Any]]] = {}
            policies_by_run: dict[str, ApprovalPolicy | None] = {}

            if inbox_run_ids:
                inbox_ph = ", ".join("?" for _ in inbox_run_ids)
                for row in conn.execute(
                    f"SELECT * FROM milestones WHERE run_id IN ({inbox_ph}) ORDER BY idx ASC",
                    inbox_run_ids,
                ).fetchall():
                    milestones_by_run[str(row["run_id"])].append(dict(row))
                for row in conn.execute(
                    f"SELECT * FROM tasks WHERE run_id IN ({inbox_ph}) ORDER BY created_at ASC, id ASC",
                    inbox_run_ids,
                ).fetchall():
                    tasks_by_run[str(row["run_id"])].append(dict(row))
                for row in conn.execute(
                    f"SELECT d.* FROM run_decisions d JOIN runs r ON r.id = d.run_id "
                    f"WHERE d.run_id IN ({inbox_ph}) AND d.status = 'open' AND r.archived_at IS NULL "
                    "ORDER BY d.created_at, d.rowid",
                    inbox_run_ids,
                ).fetchall():
                    open_decisions_by_run[str(row["run_id"])].append(cast(RunDecision, dict(row)))
                for rid, decisions in open_decisions_by_run.items():
                    if not decisions:
                        continue
                    run_events = events_by_run.get(rid, ())
                    payloads: dict[str, dict[str, Any]] = {}
                    for ev in run_events:
                        if ev["kind"] == "waiting_human_decision":
                            parsed = json.loads(ev["payload_json"])
                            if decision_id := parsed.get("decision_id"):
                                payloads[decision_id] = {**parsed, "prompt": ev["message"]}
                    waiting_payloads_by_run[rid] = payloads
                    latest_policy: ApprovalPolicy | None = None
                    for ev in reversed(run_events):
                        if ev["kind"] == "approval_policy_updated":
                            policy = ApprovalPolicy.from_dict(json.loads(ev["payload_json"]))
                            if latest_policy is None or policy.version > latest_policy.version:
                                latest_policy = policy
                    policies_by_run[rid] = latest_policy

            return {
                "runs": runs,
                "events_after": events_after,
                "milestones_by_run": milestones_by_run,
                "tasks_by_run": tasks_by_run,
                "events_by_run": events_by_run,
                "open_decisions_by_run": open_decisions_by_run,
                "waiting_payloads_by_run": waiting_payloads_by_run,
                "policies_by_run": policies_by_run,
            }

    def update_run_status(
        self,
        run_id: str,
        status: RunStatus,
        summary: str | None = None,
        human_prompt: str | None = None,
        plan_path: str | None = None,
        *,
        preserve_pause: bool = False,
    ) -> None:
        now = time.time()
        finished_at = now if status in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.SUPERSEDED) else None
        fields = dict(status=status.value, updated_at=now, summary=summary, human_prompt=human_prompt,
                      plan_path=plan_path, finished_at=finished_at)
        changes = {key: value for key, value in fields.items() if value is not None}
        assignments = ", ".join(f"{key} = ?" for key in changes)
        values: list[Any] = [*changes.values(), run_id]
        with self._connect() as conn:
            if status == RunStatus.READY_FOR_FINAL_GATE and self._repair_contract(conn, run_id) == Contract.V1:
                raise SchemaValidationError("Use mark_run_ready for verified delivery")
            if status in (RunStatus.RUNNING, RunStatus.SUPERSEDED):
                conn.execute("BEGIN IMMEDIATE")
                self._reap_stale_locks_in_conn(conn)
            if status not in (RunStatus.PLANNING, RunStatus.RUNNING, RunStatus.PAUSED):
                # 在途调用的迟到状态不能覆盖已经提交的停车。
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                if (conn.execute("SELECT 1 FROM runs WHERE id=? AND status='PAUSED'", (run_id,)).fetchone()
                        and (preserve_pause or self._phase_state(conn, run_id).get("limit_pause"))):
                    return
            if status == RunStatus.RUNNING:
                current = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
                if current and current["status"] not in _TERMINAL_RUN_STATUSES:
                    conflict = self._conflicting_run(conn, current)
                    if conflict:
                        raise ActiveRunError(f"Repository already has active run {conflict}")
            if status == RunStatus.SUPERSEDED:
                self._check_phase_limits(conn, run_id, require_settled=True)
                placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
                where = (f"archived_at IS NULL AND status IN ({placeholders}) AND NOT EXISTS "
                         "(SELECT 1 FROM run_stop_requests WHERE run_id = runs.id) AND NOT EXISTS "
                         "(SELECT 1 FROM run_execution_locks WHERE run_id = runs.id)")
                values.extend(item.value for item in _ACTIVE_RUN_STATUSES)
            else:
                where = "archived_at IS NULL AND status != ?"
                values.append(RunStatus.SUPERSEDED.value)
                if status in (RunStatus.PLANNING, RunStatus.RUNNING):
                    where += " AND status != ?"
                    values.append(RunStatus.PAUSED.value)
                if status == RunStatus.RUNNING:
                    where += " AND status NOT IN (?, ?)"
                    values.extend((RunStatus.COMPLETED.value, RunStatus.FAILED.value))
                if status != RunStatus.PAUSED:
                    where += " AND NOT EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id)"
            updated = conn.execute(f"UPDATE runs SET {assignments} WHERE id = ? AND {where}", values)
            if updated.rowcount == 0:
                row = conn.execute("SELECT status, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
                if row and row["archived_at"] is not None:
                    raise RunTerminalError(run_id, "ARCHIVED")
                if row and row["status"] == RunStatus.SUPERSEDED.value:
                    if status == RunStatus.SUPERSEDED:
                        return
                    raise RunTerminalError(run_id, row["status"])
                if row and status == RunStatus.RUNNING and row["status"] in _TERMINAL_RUN_STATUSES:
                    raise RunTerminalError(run_id, row["status"])
                # An executor already in flight may finish writes while stopping;
                # its late status updates must not undo the stop request.
                if row and conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone():
                    if status in (RunStatus.RUNNING, RunStatus.SUPERSEDED):
                        raise ActiveRunError(f"Run {run_id} is stopping for replan")
                    return
                if row and row["status"] == RunStatus.PAUSED.value and status in (RunStatus.PLANNING, RunStatus.RUNNING):
                    if plan_path is not None:
                        conn.execute(
                            "UPDATE runs SET plan_path = ?, updated_at = ? WHERE id = ? AND status = ?",
                            (plan_path, now, run_id, RunStatus.PAUSED.value),
                        )
                    return
                if (row and status == RunStatus.SUPERSEDED
                    and conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()):
                    raise ActiveRunError(f"Run {run_id} still has an executor")
                if row and status == RunStatus.SUPERSEDED:
                    raise ValueError(f"Run {run_id} cannot be superseded from {row['status']}")
            if status == RunStatus.FAILED:
                self._fail_running_milestones(conn)

    def pause_run(self, run_id: str, summary: str | None = None, *, manual_request: str | None = None) -> None:
        """Pause a live run without reopening an approved, failed or superseded run."""
        with self._write_transaction() as conn:
            self._ensure_no_background_approval(conn, run_id)
            updated = conn.execute(
                "UPDATE runs SET status = ?, summary = COALESCE(?, summary), updated_at = ? WHERE id = ? "
                "AND archived_at IS NULL AND status NOT IN (?, ?, ?) AND (? IS NULL OR repo_path = ?)",
                (RunStatus.PAUSED.value, summary, time.time(), run_id, *(s.value for s in _TERMINAL_RUN_STATUSES),
                 self.workspace, self.workspace),
            )
            if updated.rowcount == 0:
                row = self._find_run_row(conn, run_id)
                if row is None:
                    raise ValueError(f"Run '{run_id}' not found")
                if row["archived_at"] is not None:
                    raise RunTerminalError(run_id, "ARCHIVED")
                raise RunTerminalError(run_id, row["status"])
            if manual_request is not None:
                self._log_event_in_conn(conn, run_id, "run_paused", actor="human", message=manual_request)

    @contextmanager
    def daemon_launch(self, run_id: str, failure_status: RunStatus) -> Iterator[None]:
        """Record a failed spawn without changing a run another executor has already claimed."""
        try:
            yield
        except Exception as exc:
            with self._write_transaction(reap=True) as conn:
                self._record_daemon_spawn_failure(conn, run_id, failure_status, exc)
            raise

    @staticmethod
    def _record_daemon_spawn_failure(
        conn: sqlite3.Connection, run_id: str, status: RunStatus, exc: Exception,
    ) -> str:
        now = time.time()
        message = f"Detached daemon failed to start ({exc})"
        conn.execute("UPDATE runs SET status = ?, summary = ?, updated_at = ?, finished_at = ? "
                     "WHERE id = ? AND status IN ('PENDING','RUNNING') AND NOT EXISTS "
                     "(SELECT 1 FROM run_execution_locks WHERE run_id = runs.id)",
                     (status.value, message, now, now if status == RunStatus.FAILED else None, run_id))
        conn.execute("INSERT INTO events (run_id, kind, message, created_at) VALUES (?, 'daemon_spawn_failed', ?, ?)",
                     (run_id, message, now))
        return message

    def _ensure_resume_admission(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        """Check blockers shared by normal resumption and resumption from FAILED."""
        run_id = row["id"]
        if row["archived_at"] is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        self._repair_contract(conn, run_id)
        self._ensure_no_background_approval(conn, run_id)
        self._reap_stale_locks_in_conn(conn)
        self._check_phase_limits(conn, run_id, require_settled=True)
        if self._executor_or_stop_pending(conn, run_id):
            raise ActiveRunError(f"Run {run_id} is stopping or still has an executor")
        open_decisions = self._list_open_decisions_in_conn(conn, run_id)
        signoff = self._pending_milestone_signoff(conn, run_id)
        if any(item["decision_kind"] == "milestone_signoff" for item in open_decisions) or (
            signoff is not None and not json.loads(signoff["payload_json"]).get("decision_id")
        ):
            raise ActiveRunError(f"Run {run_id} requires milestone signoff before resuming")
        if open_decisions:
            raise ActiveRunError(f"Run {run_id} has open human decisions")
        conflict = self._conflicting_run(conn, row)
        if conflict:
            raise ActiveRunError(f"Repository already has active run {conflict}")

    def latest_event_id(self, run_id: str) -> int:
        """Capture a request boundary before it waits for another operation."""
        with self._connect() as conn:
            return _latest_event_id(conn, run_id)

    def resume_run(self, run_id: str, *, manual_request: str | None = None,
                   observed_event_id: int | None = None) -> int | None:
        """Manual controls consume one pause. An auto retry gets its event ID back only if still current."""
        retry = manual_request is None and observed_event_id is not None
        with self._write_transaction() as conn:
            row = self._require_decision_run(conn, run_id)
            if retry and row["status"] != RunStatus.PAUSED:
                return None
            if row["status"] in _TERMINAL_RUN_STATUSES:
                raise RunTerminalError(run_id, row["status"])
            self._ensure_resume_admission(conn, row)
            if manual_request is not None and row["status"] != RunStatus.PAUSED:
                raise ActiveRunError(f"Run {run_id} is not paused")
            # Reject and revise pause the run through the answer itself, without a run_paused event.
            if observed_event_id is not None and conn.execute(
                "SELECT 1 FROM events WHERE run_id=? AND id>? AND "
                "((? AND kind IN ('failure_retried','executor_recovered')) OR "
                "(actor='human' AND (kind IN ('run_paused','run_resumed') OR "
                "(kind='human_decision' AND json_extract(payload_json,'$.decision') IN ('reject','revise'))))) LIMIT 1",
                (run_id, observed_event_id, retry),
            ).fetchone():
                if retry:
                    return None
                raise ActiveRunError(f"Run {run_id} was paused again while waiting to resume")
            event_id = observed_event_id
            if manual_request is not None:
                event_id = self._log_event_in_conn(conn, run_id, "run_resumed", actor="human", message=manual_request)
            conn.execute("UPDATE runs SET status = ?, updated_at = ? WHERE id = ?",
                         (RunStatus.RUNNING.value, time.time(), run_id))
            return event_id

    def auto_retry_hold(self, run_id: str, events: list[dict[str, Any]]) -> str | None:
        """Preview the refusal reason. Only retry_failed_run can admit a retry."""
        from . import diagnosis

        with self._connect() as conn:
            conn.execute("BEGIN")
            if not self._find_run_row(conn, run_id) or read_snapshot(conn, run_id) is None:
                return "superseded"
            try:
                self._check_auto_retry(conn, run_id, events)
            except diagnosis.DiagnosisError as exc:
                return exc.code
        return None

    def _check_auto_retry(
        self, conn: sqlite3.Connection, run_id: str, events: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        """Charge exactly the explicit targets of the event about to be committed."""
        from . import diagnosis

        tasks = dict(conn.execute(
            "SELECT id,milestone_id FROM tasks WHERE run_id=? AND status='FAILED' ORDER BY id", (run_id,)
        ))
        milestones = [r[0] for r in conn.execute(
            "SELECT id FROM milestones WHERE run_id=? AND status='FAILED' ORDER BY idx", (run_id,)
        )]
        parents = set(tasks.values())
        explicit = [mid for mid in milestones if mid not in parents]
        nodes = [NodeKey(run_id, "task", tid) for tid in tasks]
        nodes += [NodeKey(run_id, "milestone", mid) for mid in explicit]
        if not nodes:
            raise diagnosis.DiagnosisError("no_retry_targets", "No failed node to retry.")
        used = 0
        for run in self.get_run_lineage_chain(run_id, conn=conn):
            for row in conn.execute(
                "SELECT id,kind,payload_json FROM events WHERE run_id=? AND kind='failure_retried'", (run["id"],)
            ):
                data = json.loads(row["payload_json"])
                if data.get("source") != "auto_apply":
                    continue
                scope = RetryScope.from_event({**row, "payload": data})
                if run["id"] == run_id and any(scope.retries(node) for node in nodes):
                    raise diagnosis.DiagnosisError("repeat_after_auto_apply", "Node already retried automatically.")
                used += len(scope.task_ids) + len(scope.milestone_ids)
        if used + len(nodes) > 3:
            raise diagnosis.DiagnosisError("auto_apply_chain_limit", "Insufficient automatic retries for this batch.")
        for node in nodes + [NodeKey(run_id, "milestone", mid) for mid in parents]:
            if hold := diagnosis.node_repair_hold(self._repair_state(conn, node), node, events):
                raise diagnosis.DiagnosisError(hold, "Repair is on hold.")
        payload = {"task_ids": list(tasks), "milestone_ids": explicit}
        if parents:
            payload["reopened_milestone_ids"] = [mid for mid in milestones if mid in parents]
        return payload

    def _retry_result(self, conn: sqlite3.Connection, run_id: str, task_ids: Sequence[str],
                      applied: dict[str, Any] | None, resume_message: str | None, actor: str = "human") -> RetriedTasks:
        result = RetriedTasks(task_ids, applied=applied)
        if resume_message is not None:
            result.resume_event_id = self._log_event_in_conn(
                conn, run_id, "run_resumed", actor=actor, message=resume_message)
        return result

    def retry_failed_run(
        self,
        run_id: str,
        *,
        note: str | None = None,
        note_source: str | None = None,
        diagnosis_id: str | None = None,
        scope_extension: dict[str, Any] | None = None,
        gate_timeout_sec: int | None = None,
        idempotency_key: str | None = None,
        actor: str = "human",
        source: str = "human",
        setting: str | None = None,
        retry_model: str | None = None,
        retry_task_ids: Sequence[str] | None = None,
        cfg: BatonConfig | None = None,
        before_retry: Callable[[], None] | None = None,
        resume_message: str | None = None,
    ) -> RetriedTasks:
        """Reopen a FAILED run: failed tasks and milestones go back to PENDING with fresh retry budgets.

        With ``retry_task_ids`` (repair_contract=1 only) just those failed tasks are reset. Their
        milestone is reopened for scheduling without a fresh repair budget, and the other failed
        tasks stay FAILED. Returns the reset task IDs. By default the run is left PAUSED. With ``resume_message`` it
        becomes RUNNING and records ``run_resumed`` in the same transaction. The optional parts (a
        note for the next prompt, a scope extension, a longer gate timeout, a model override) are validated and
        recorded as events in the same transaction; a known ``idempotency_key`` returns the earlier
        result without writing. ``before_retry`` runs after validation and before writing the retry.
        Raises ``diagnosis.DiagnosisError`` for a rejected option.
        """
        from . import diagnosis  # diagnosis imports this module

        options = (note, note_source, diagnosis_id, scope_extension, gate_timeout_sec, idempotency_key, retry_model,
                   retry_task_ids)
        extended = source != "human" or any(option is not None for option in options)
        now = time.time()
        with self._write_transaction(reap=True) as conn:
            row = self._require_decision_run(conn, run_id)
            contract = self._repair_contract(conn, run_id)
            events = [dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,),
            )] if extended else []
            if idempotency_key is not None:
                replay = diagnosis.find_retry_replay(events, idempotency_key)
                if replay is not None:
                    if replay.get("mode") == "handoff":
                        raise diagnosis.DiagnosisError(
                            "idempotency_key_conflict", "idempotency_key was already used for a handoff.",
                        )
                    diagnosis.check_retry_replay(replay, retry_task_ids, retry_model)
                    return RetriedTasks(replay.get("task_ids") or [], applied=replay.get("applied"), replayed=True)
            if row["status"] != RunStatus.FAILED.value:
                raise RunNotFailedError(f"Run {run_id} is {row['status']}, not FAILED")
            self._ensure_resume_admission(conn, row)
            if source == "auto_apply" and any(e["kind"] == SNAPSHOT_EVENT for e in events):
                latest = next((e["kind"] for e in reversed(events)
                               if e["kind"] in ("limit_reached", "failure_retried", "run_resumed")), None)
                if latest == "limit_reached":
                    raise ActiveRunError("触顶停车后需要人工重试")
            automatic = source == "auto_apply"
            if automatic:
                failed = {r["id"] for r in conn.execute(
                    "SELECT id FROM tasks WHERE run_id=? AND status='FAILED'", (run_id,)
                )}
                if diagnosis.parked_failures(events, failed):
                    raise diagnosis.DiagnosisError("parked_failures", "Select remaining failed tasks explicitly.")
            snapshot = read_snapshot(conn, run_id) if automatic or note_source == "diagnosis" else None
            if snapshot is not None:
                result = diagnosis.completed_retry_diagnosis(events, diagnosis_id)
                note, note_source = diagnosis.retry_diagnosis_note(result), "diagnosis"
                if automatic:
                    policy = self._latest_approval_policy_in_conn(conn, run_id)
                    proposal, reason = diagnosis.auto_proposal(
                        run_id, result, events, failed, policy.policy if policy else snapshot.approval_policy, True,
                    )
                    if (not proposal or retry_model is not None or proposal.get("scope_extension") != scope_extension
                            or proposal.get("gate_timeout_sec") != gate_timeout_sec):
                        raise diagnosis.DiagnosisError(reason or "invalid_auto_retry", "No matching automatic action.")
            plan = None
            if extended:
                plan = diagnosis.plan_retry(
                    Path(row["repo_path"]), events,
                    [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE run_id = ?", (run_id,))],
                    [dict(r) for r in conn.execute("SELECT * FROM milestones WHERE run_id = ?", (run_id,))],
                    note=note, note_source=note_source, diagnosis_id=diagnosis_id, scope_extension=scope_extension,
                    gate_timeout_sec=gate_timeout_sec, idempotency_key=idempotency_key,
                    retry_model=retry_model, retry_task_ids=retry_task_ids, cfg=cfg,
                    contract=contract,
                )
            selection = plan.pop("selection", None) if plan is not None else None
            payload: dict[str, Any] | None = None
            if automatic and snapshot is not None:
                payload = self._check_auto_retry(conn, run_id, events)
                if row["plan_path"]:
                    from .unattended_audit import plan_fingerprint

                    payload["plan_commands_sha256"] = plan_fingerprint(row["plan_path"])
                task_ids = payload["task_ids"]
                milestone_ids = payload["milestone_ids"] + payload.get("reopened_milestone_ids", [])
                if selection is not None and (selection["remaining_task_ids"] or payload["milestone_ids"]):
                    raise diagnosis.DiagnosisError("parked_failures", "Automatic retries must cover all failed nodes.")
            elif selection is None:
                task_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM tasks WHERE run_id = ? AND status = ? ORDER BY id",
                    (run_id, TaskStatus.FAILED.value),
                )]
                milestone_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM milestones WHERE run_id = ? AND status = ? ORDER BY idx",
                    (run_id, TaskStatus.FAILED.value),
                )]
            else:
                task_ids, milestone_ids = selection["task_ids"], []
            if payload is None:
                payload = {"task_ids": task_ids, "milestone_ids": milestone_ids}
            if before_retry is not None:
                before_retry()
            # Only the reset tasks start a new cycle. Unselected failures keep their status and counters.
            if self._repair_contract(conn, run_id) == Contract.V1:
                conn.executemany(
                    "UPDATE tasks SET escalated=0, current_role=assignee_role "
                    "WHERE run_id=? AND id=? AND status=?",
                    [(run_id, task_id, TaskStatus.FAILED.value) for task_id in task_ids],
                )
            conn.executemany(
                "UPDATE tasks SET status = ?, self_heal_count = 0, review_reject_count = 0, updated_at = ? "
                "WHERE run_id = ? AND id = ? AND status = ?",
                [(TaskStatus.PENDING.value, now, run_id, task_id, TaskStatus.FAILED.value) for task_id in task_ids],
            )
            conn.executemany(
                "UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND id = ? AND status = ?",
                [(TaskStatus.PENDING.value, now, run_id, milestone_id, TaskStatus.FAILED.value)
                 for milestone_id in (milestone_ids if selection is None else [selection["milestone_id"]])],
            )
            status = RunStatus.RUNNING if resume_message is not None else RunStatus.PAUSED
            conn.execute("UPDATE runs SET status = ?, finished_at = NULL, updated_at = ? WHERE id = ?",
                         (status.value, now, run_id))

            def insert(kind: str, message: str, payload: dict[str, Any], task_id: str | None = None) -> int:
                cursor = conn.execute(
                    "INSERT INTO events (run_id, task_id, kind, actor, message, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run_id, task_id, kind, actor, message, json.dumps(payload, ensure_ascii=False), now),
                )
                return int(cursor.lastrowid)

            if contract == Contract.V1:
                payload["repair_contract"] = 1
            if selection is not None:
                # The parent is reopened only so the selected tasks can run: its cycle and used rounds stay.
                payload.update(reopened_milestone_ids=[selection["milestone_id"]], retry_task_ids=task_ids,
                               remaining_task_ids=selection["remaining_task_ids"])
            applied = None
            if plan is not None:
                # The approval policy in force, so a briefing can set the action beside it.
                policy_snapshot = self._latest_approval_policy_in_conn(conn, run_id)
                signature = {"diagnosis_id": plan["diagnosis_id"], "actor": actor, "source": source,
                             **({"setting": setting} if setting else {}),
                             **({"policy_version": policy_snapshot.policy.version} if policy_snapshot else {})}
                scope_id = gate_id = None
                if plan["scope"] is not None:
                    scope = plan["scope"]
                    scope_id = insert(
                        diagnosis.SCOPE_EXTENDED,
                        f"Added {', '.join(scope['added_paths'])} to {scope['task_id']} allowed_paths",
                        {**scope, "failure_epoch": plan["failure_epoch"], **signature}, task_id=scope["task_id"],
                    )
                if plan["gate"] is not None:
                    gate_id = insert(
                        diagnosis.GATE_TIMEOUT_EXTENDED,
                        f"Gate timeout extended to {plan['gate']['timeout_sec']}s", {**plan["gate"], **signature},
                    )
                applied = {"scope_extension_event_id": scope_id, "gate_timeout_event_id": gate_id, "note": plan["note"]}
                payload.update(
                    note=plan["note"], note_source=plan["note_source"], diagnosis_id=plan["diagnosis_id"],
                    idempotency_key=plan["idempotency_key"], source=source, applied=applied,
                    **({"setting": setting} if setting else {}),
                    **({"policy_version": signature["policy_version"]} if "policy_version" in signature else {}),
                )
                if retry_model is not None:
                    applied["retry_model"] = payload["retry_model"] = plan["retry_model"]
            message = f"Retrying failed run ({', '.join(task_ids) or 'no failed tasks'})"
            if selection is not None and selection["remaining_task_ids"]:
                message += f"; still failed: {', '.join(selection['remaining_task_ids'])}"
            retry_id = insert("failure_retried", message, payload)
            result = self._retry_result(conn, run_id, task_ids, applied, resume_message, actor)
            result.retry_event_id = retry_id
            return result

    def interrupt_retry_for_takeover(self, run_id: str, reason: str) -> bool:
        """Restore failure targets when takeover cleanup blocks execution before dispatch."""
        from . import diagnosis  # diagnosis imports this module

        with self._write_transaction() as conn:
            run = self._find_run_row(conn, run_id)
            if run is None or run["status"] not in (RunStatus.PENDING.value, RunStatus.RUNNING.value):
                return False
            if conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone():
                return False
            retry = conn.execute(
                "SELECT id, payload_json FROM events WHERE run_id = ? AND kind = 'failure_retried' "
                "ORDER BY id DESC LIMIT 1", (run_id,),
            ).fetchone()
            if retry is None:
                return False
            payload = json.loads(retry["payload_json"])
            reopened = [*(payload.get("milestone_ids") or []), *(payload.get("reopened_milestone_ids") or [])]
            if payload.get("mode") == "handoff" or not reopened:
                return False
            # A milestone that already started in this retry must keep the progress it made.
            milestones = {
                row["id"]: row["status"] for row in conn.execute(
                    "SELECT id, status FROM milestones WHERE run_id = ?", (run_id,),
                )
            }
            if any(milestones.get(mid) != TaskStatus.PENDING.value for mid in reopened):
                return False
            now = time.time()
            for table, ids in (("milestones", reopened), ("tasks", payload.get("task_ids", []))):
                conn.executemany(
                    f"UPDATE {table} SET status = ?, updated_at = ? WHERE run_id = ? AND id = ? AND status = ?",
                    [(TaskStatus.FAILED.value, now, run_id, item, TaskStatus.PENDING.value) for item in ids],
                )
            conn.execute(
                "UPDATE runs SET status = ?, finished_at = ?, updated_at = ? WHERE id = ?",
                (RunStatus.FAILED.value, now, now, run_id),
            )
            # Retain the attempt in the timeline while withdrawing its replay key, epoch and retry overlays.
            conn.execute(
                "UPDATE events SET kind = 'failure_retry_interrupted', message = ?, payload_json = ? WHERE id = ?",
                (reason, json.dumps({**payload, "reason": reason}, ensure_ascii=False), retry["id"]),
            )
            paired_resume = conn.execute(
                "SELECT id, kind, payload_json FROM events WHERE run_id = ? AND id > ? ORDER BY id ASC LIMIT 1",
                (run_id, retry["id"]),
            ).fetchone()
            if paired_resume is not None and paired_resume["kind"] == "run_resumed":
                resume_payload = json.loads(paired_resume["payload_json"] or "{}")
                conn.execute(
                    "UPDATE events SET kind = 'run_resume_interrupted', message = ?, payload_json = ? "
                    "WHERE id = ? AND run_id = ? AND kind = 'run_resumed'",
                    (reason, json.dumps({**resume_payload, "reason": reason}, ensure_ascii=False),
                     paired_resume["id"], run_id),
                )
            applied = payload.get("applied") or {}
            for key, kind in (
                ("scope_extension_event_id", diagnosis.SCOPE_EXTENDED),
                ("gate_timeout_event_id", diagnosis.GATE_TIMEOUT_EXTENDED),
            ):
                if event_id := applied.get(key):
                    conn.execute(
                        "UPDATE events SET kind = ? WHERE id = ? AND run_id = ? AND kind = ?",
                        (f"{kind}_withdrawn", event_id, run_id, kind),
                    )
        return True

    def return_handoff_run(
        self,
        run_id: str,
        *,
        milestone_id: str,
        branch_name: str,
        baseline_sha: str,
        handoff_sha: str,
        note: str | None = None,
        idempotency_key: str | None = None,
        rerun_failed_tasks: bool | None = None,
        changed_files: Sequence[str] | None = None,
        before_return: Callable[[], None] | None = None,
        resume_message: str | None = None,
    ) -> RetriedTasks:
        """Record a verified manual commit and reopen the failed run.

        Run ``before_return`` after validating admission and the milestone, inside the write
        transaction. With ``resume_message`` the run becomes RUNNING and records ``run_resumed``.
        Otherwise it is left PAUSED.
        """
        from . import diagnosis  # diagnosis imports this module

        if rerun_failed_tasks is not None and type(rerun_failed_tasks) is not bool:
            raise diagnosis.DiagnosisError("invalid_handoff_option", "rerun_failed_tasks must be a boolean.")
        with self._write_transaction() as conn:
            if idempotency_key is not None:
                try:
                    validate_idempotency_key(idempotency_key)
                except ValueError as exc:
                    raise diagnosis.DiagnosisError("invalid_idempotency_key", str(exc)) from exc
            if note is not None and (not isinstance(note, str) or len(note) > diagnosis.MAX_NOTE_CHARS):
                raise diagnosis.DiagnosisError(
                    "invalid_note", f"note must be text of at most {diagnosis.MAX_NOTE_CHARS} characters.",
                )
            clean_note = (note.strip() or None) if note is not None else None

            row = self._require_decision_run(conn, run_id)
            self._repair_contract(conn, run_id)
            if idempotency_key is not None:
                events = [dict(r) for r in conn.execute(
                    "SELECT * FROM events WHERE run_id = ? AND kind = 'failure_retried' ORDER BY id", (run_id,),
                )]
                replay = diagnosis.find_retry_replay(events, idempotency_key)
                if replay is not None:
                    if replay.get("mode") != "handoff":
                        raise diagnosis.DiagnosisError(
                            "idempotency_key_conflict", "idempotency_key was already used for a non-handoff retry.",
                        )
                    diagnosis.check_handoff_replay(replay, rerun_failed_tasks, receipt={
                        "handoff_sha": handoff_sha, "baseline_sha": baseline_sha, "branch_name": branch_name,
                        "handoff_milestone_id": milestone_id,
                    })
                    return RetriedTasks(replay.get("task_ids") or [], applied=replay.get("applied"), replayed=True)

            if row["status"] != RunStatus.FAILED.value:
                raise RunNotFailedError(f"Run {run_id} is {row['status']}, not FAILED")
            self._ensure_resume_admission(conn, row)
            if self._repair_contract(conn, run_id) == Contract.V1:
                return self._return_handoff_v1(
                    conn, run_id, milestone_id=milestone_id, branch_name=branch_name, baseline_sha=baseline_sha,
                    handoff_sha=handoff_sha, note=clean_note, idempotency_key=idempotency_key,
                    rerun_failed_tasks=rerun_failed_tasks, changed_files=changed_files,
                    before_return=before_return, resume_message=resume_message)

            now = time.time()
            milestone = conn.execute(
                "UPDATE milestones SET status = ?, review_json = NULL, updated_at = ? WHERE run_id = ? AND id = ?",
                (TaskStatus.PENDING.value, now, run_id, milestone_id),
            )
            if milestone.rowcount != 1:
                raise ValueError(f"Run {run_id} has no milestone {milestone_id!r}")
            if before_return is not None:
                before_return()

            failed_rows = conn.execute(
                "SELECT id, spec_json, last_error FROM tasks WHERE run_id = ? AND milestone_id = ? AND status = ? ORDER BY id",
                (run_id, milestone_id, TaskStatus.FAILED.value),
            ).fetchall()
            resolved_task_ids: list[str] = []
            rerun_task_ids: list[str] = []
            for failed_row in failed_rows:
                task_id = failed_row["id"]
                if rerun_failed_tasks is True:
                    rerun_task_ids.append(task_id)
                elif rerun_failed_tasks is False:
                    resolved_task_ids.append(task_id)
                elif _should_rerun_after_handoff(failed_row, changed_files):
                    rerun_task_ids.append(task_id)
                else:
                    resolved_task_ids.append(task_id)

            if resolved_task_ids:
                placeholders = ", ".join("?" for _ in resolved_task_ids)
                conn.execute(
                    f"UPDATE tasks SET status = ?, last_error = NULL, updated_at = ? "
                    f"WHERE run_id = ? AND milestone_id = ? AND id IN ({placeholders})",
                    (TaskStatus.PASSED.value, now, run_id, milestone_id, *resolved_task_ids),
                )
            if rerun_task_ids:
                placeholders = ", ".join("?" for _ in rerun_task_ids)
                conn.execute(
                    "UPDATE tasks SET status = ?, attempts = 0, self_heal_count = 0, "
                    "review_reject_count = 0, escalated = 0, last_error = NULL, worktree_path = NULL, "
                    f"updated_at = ? WHERE run_id = ? AND milestone_id = ? AND id IN ({placeholders})",
                    (TaskStatus.PENDING.value, now, run_id, milestone_id, *rerun_task_ids),
                )
            all_task_ids = sorted([*resolved_task_ids, *rerun_task_ids])
            conn.execute("UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND status = ?",
                         (TaskStatus.PENDING.value, now, run_id, TaskStatus.FAILED.value))
            status = RunStatus.RUNNING if resume_message is not None else RunStatus.PAUSED
            conn.execute("UPDATE runs SET status = ?, finished_at = NULL, updated_at = ? WHERE id = ?",
                         (status.value, now, run_id))

            receipt = {"branch_name": branch_name, "baseline_sha": baseline_sha, "handoff_sha": handoff_sha}
            applied: dict[str, Any] = {"handoff_sha": handoff_sha, "note": clean_note}
            if rerun_failed_tasks is not None:
                applied["rerun_failed_tasks"] = rerun_failed_tasks
            returned_payload: dict[str, Any] = {
                "milestone_id": milestone_id, **receipt, "resolved_task_ids": resolved_task_ids,
                **({"rerun_task_ids": rerun_task_ids} if (rerun_task_ids or rerun_failed_tasks is not None) else {}),
                **({"note": clean_note} if clean_note else {}),
            }
            self._log_event_in_conn(
                conn, run_id, "manual_handoff_returned", actor="human", milestone_id=milestone_id,
                message=f"Handed back manual commit {handoff_sha[:7]} on {branch_name}",
                payload=returned_payload,
            )
            self._log_event_in_conn(
                conn, run_id, "failure_retried", actor="human",
                message=f"Resumed {milestone_id} after manual handoff ({handoff_sha[:7]})",
                payload={
                    "task_ids": all_task_ids, "milestone_ids": [milestone_id], "source": "human", "mode": "handoff",
                    **({"rerun_task_ids": rerun_task_ids} if (rerun_task_ids or rerun_failed_tasks is not None) else {}),
                    **receipt, "note": clean_note, "note_source": "human" if clean_note else None,
                    "diagnosis_id": None, "idempotency_key": idempotency_key, "applied": applied,
                },
            )
            return self._retry_result(conn, run_id, all_task_ids, applied, resume_message)

    def _return_handoff_v1(
        self, conn: sqlite3.Connection, run_id: str, *, milestone_id: str, branch_name: str, baseline_sha: str,
        handoff_sha: str, note: str | None, idempotency_key: str | None, rerun_failed_tasks: bool | None,
        changed_files: Sequence[str] | None, before_return: Callable[[], None] | None, resume_message: str | None,
    ) -> RetriedTasks:
        """Freeze the per-task handoff plan. Nothing passes here: verification runs on the fixed commit later."""
        from . import diagnosis, git_ops, handoff

        milestone = conn.execute("SELECT status,branch_name FROM milestones WHERE run_id = ? AND id = ?",
                                 (run_id, milestone_id)).fetchone()
        if milestone is None:
            raise ValueError(f"Run {run_id} has no milestone {milestone_id!r}")
        events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,))]
        if any(e["kind"] == "manual_handoff_returned" and json.loads(e["payload_json"]).get("handoff_sha") == handoff_sha
               for e in events):
            # A second request with another key must not apply the same manual commit again.
            raise diagnosis.DiagnosisError("handoff_already_returned",
                                           f"Manual commit {handoff_sha[:7]} was already handed back.")
        tasks = [dict(r) for r in conn.execute(
            "SELECT id, status, spec_json, last_error FROM tasks WHERE run_id = ? AND milestone_id = ? ORDER BY id",
            (run_id, milestone_id))]
        states = {t["id"]: self._repair_state(conn, NodeKey(run_id, "task", t["id"])) for t in tasks}
        if milestone["branch_name"] != branch_name or milestone["status"] != TaskStatus.FAILED:
            raise diagnosis.DiagnosisError("handoff_changed", "Wrong handoff branch or milestone.")
        repo = Path(self._find_run_row(conn, run_id)["repo_path"])
        operations = handoff.handoff_operations(repo, branch_name, baseline_sha, handoff_sha)
        if set(operations) != set(changed_files or ()):
            raise diagnosis.DiagnosisError("handoff_changed", "The handoff change list does not match Git.")
        grants = {tid: self._grants_in_conn(conn, s.node) for tid, s in states.items() if s}
        # A fresh implementation establishes its own delivery. A retry of review or repair alone does not.
        writer_cycles = {}
        for event in events:
            if event["kind"] != "role_invoked" or not (state := states.get(event["task_id"])):
                continue
            call = json.loads(event["payload_json"])
            cycle = call.get("cycle", 0)
            if call.get("purpose") == "task_execute" and cycle <= state.cycle:
                writer_cycles[event["task_id"]] = cycle
        deliveries = {}
        initial_deliveries = {}
        for task in tasks:
            tid = task["id"]
            prior = states[tid]
            allowed = json.loads(task["spec_json"]).get("allowed_paths")
            if prior:
                git_ops.check_candidate_ref(repo, prior.candidate)
                deliveries[tid] = git_ops.delivery_paths(repo, prior.candidate)
                if not allowed:
                    # A path may be approved and handed back before the first repair is dispatched.
                    cycle = writer_cycles.get(tid, 0)
                    reviewed = (r.review.request.candidate for r in prior.reviews)
                    initial = next((c for c in reviewed if c.cycle == cycle), None)
                    if not initial:
                        initial = next((c for c in prior.superseded_candidates if c.cycle == cycle), None)
                    if initial and initial != prior.candidate:
                        initial_deliveries[tid] = git_ops.delivery_paths(repo, initial)
            elif not allowed:
                prepared = next((e for e in reversed(events) if e["kind"] == "task_merge_prepared"
                                 and e["task_id"] == tid), None)
                if prepared:
                    delivery = decode_state(prepared["payload_json"]).candidate
                    git_ops.check_candidate_ref(repo, delivery)
                    deliveries[tid] = git_ops.delivery_paths(repo, delivery)
        parent = self._repair_state(conn, NodeKey(run_id, "milestone", milestone_id))
        parent_grants = self._grants_in_conn(conn, parent.node) if parent else ()
        plan, record = _plan_handoff(run_id, milestone_id, baseline_sha, handoff_sha, tasks, events, states,
                                     changed_files, rerun_failed_tasks, operations=operations, grants=grants,
                                     deliveries=deliveries, initial_deliveries=initial_deliveries,
                                     milestone_state=parent, milestone_grants=parent_grants)
        rerun_ids, verify_ids = record["rerun_task_ids"], record["verify_task_ids"]
        untouched_ids = record["untouched_task_ids"]
        if before_return is not None:
            before_return()

        now = time.time()
        conn.execute("UPDATE milestones SET status = ?, review_json = NULL, updated_at = ? WHERE run_id = ? AND id = ?",
                     (TaskStatus.PENDING.value, now, run_id, milestone_id))
        # Verify-only tasks keep their cycle counters: a handoff grants no free rounds.
        conn.executemany(
            "UPDATE tasks SET status = ?, last_error = NULL, worktree_path = NULL, updated_at = ? "
            "WHERE run_id = ? AND id = ? AND status = ?",
            [(TaskStatus.PENDING.value, now, run_id, tid, TaskStatus.FAILED.value) for tid in verify_ids])
        conn.executemany(
            "UPDATE tasks SET status = ?, attempts = 0, self_heal_count = 0, review_reject_count = 0, escalated = 0, "
            "last_error = NULL, worktree_path = NULL, updated_at = ? WHERE run_id = ? AND id = ? AND status = ?",
            [(TaskStatus.PENDING.value, now, run_id, tid, TaskStatus.FAILED.value) for tid in rerun_ids])
        status = RunStatus.RUNNING if resume_message is not None else RunStatus.PAUSED
        conn.execute("UPDATE runs SET status = ?, finished_at = NULL, updated_at = ? WHERE id = ?",
                     (status.value, now, run_id))

        targets = sorted([*rerun_ids, *verify_ids])
        receipt = {"branch_name": branch_name, "baseline_sha": baseline_sha, "handoff_sha": handoff_sha}
        applied: dict[str, Any] = {"handoff_sha": handoff_sha, "note": note}
        if rerun_failed_tasks is not None:
            applied["rerun_failed_tasks"] = rerun_failed_tasks
        groups = {"rerun_task_ids": rerun_ids, "verify_task_ids": verify_ids, "remaining_task_ids": untouched_ids}
        self._log_event_in_conn(
            conn, run_id, "manual_handoff_returned", actor="human", milestone_id=milestone_id,
            message=f"Handed back manual commit {handoff_sha[:7]} on {branch_name}",
            payload={"milestone_id": milestone_id, **receipt, "resolved_task_ids": [], **groups,
                     "handoff_plan": record, **({"note": note} if note else {})},
        )
        message = f"Resumed {milestone_id} after manual handoff ({handoff_sha[:7]})"
        if untouched_ids:
            message += f"; still failed: {', '.join(untouched_ids)}"
        self._log_event_in_conn(
            conn, run_id, "failure_retried", actor="human", message=message,
            payload={
                "task_ids": targets, "milestone_ids": [] if targets else [milestone_id],
            "source": "human", "mode": "handoff", "repair_contract": 1, "handoff_milestone_id": milestone_id,
            **({"reopened_milestone_ids": [milestone_id]} if targets else {}),
            **({"retry_task_ids": targets} if untouched_ids else {}),
            **groups, **receipt, "note": note, "note_source": "human" if note else None,
                "diagnosis_id": None, "idempotency_key": idempotency_key, "applied": applied,
            },
        )
        return self._retry_result(conn, run_id, targets, applied, resume_message)

    def complete_handoff_verification(
        self, run_id: str, task_id: str, *, handoff_sha: str, verify_cmd: str, duration_sec: float,
        verified_state: NodeState | None = None,
    ) -> bool:
        """Only a verified, unchanged manual candidate can complete without a second merge."""
        with self._write_transaction() as conn:
            if self._repair_contract(conn, run_id) != Contract.V1:
                raise SchemaValidationError("Handoff verification requires repair_contract=1")
            run = self._find_run_row(conn, run_id)
            events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))]
            obligation = handoff_verification(events, task_id)
            task = conn.execute("SELECT * FROM tasks WHERE run_id=? AND id=?", (run_id, task_id)).fetchone()
            if (not run or run["archived_at"] is not None or run["status"] != RunStatus.RUNNING
                    or not verified_state or not obligation or obligation["handoff_sha"] != handoff_sha or not task
                    or task["status"] not in (TaskStatus.RUNNING, TaskStatus.GATE_CHECKING, TaskStatus.REVIEWING)
                    or self._task_waiting(conn, run_id, task_id)
                    or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id=?", (run_id,)).fetchone()):
                return False
            self._require_handoff_proof(conn, Path(run["repo_path"]), task, verified_state, obligation, verify_cmd)
            self._update_task_in_conn(conn, run_id, task_id, status=TaskStatus.PASSED, duration_sec=duration_sec,
                                      last_error=None)
            self._log_event_in_conn(
                conn, run_id, "task_passed", actor="engine", task_id=task_id, milestone_id=obligation["milestone_id"],
                message=f"Task {task_id} verified on handed-back commit {handoff_sha[:7]}",
                payload={"handoff_sha": handoff_sha, "baseline_sha": obligation["baseline_sha"],
                         "source": "manual_handoff", "handoff_verified": True, "verify_cmd": verify_cmd,
                         "paths": obligation["paths"], "retry_event_id": obligation["retry_event_id"],
                         "candidate_id": verified_state.candidate.candidate_id, "cycle": verified_state.cycle,
                         **({} if verified_state.review_required else {"lean_proof": asdict(verified_state)})},
            )
            return True

    def freeze_merge_branches(self, run_id: str, base: str, result: str) -> None:
        """Freeze the branches actually selected at startup, including non-lineage runs."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = self._find_run_row(conn, run_id)
            if (self._repair_contract(conn, run_id) != Contract.V1 or not base or not result or base == result
                    or run["base_ref"] and base != run["base_ref"]
                    or run["start_sha"] and result != "baton/runs/" + run_id):
                raise SchemaValidationError("Invalid merge branches")
            row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='merge_branches' "
                               "ORDER BY id LIMIT 1", (run_id,)).fetchone()
            branches = {"base": base, "result": result}
            if not row:
                self._log_event_in_conn(conn, run_id, "merge_branches", payload=branches)
            elif json.loads(row[0]) != branches:
                raise SchemaValidationError("Merge branches changed")

    def _require_merge_destination(self, conn: sqlite3.Connection, rid: str, mid: str,
                                   intent: MergeIntent) -> None:
        run = self._find_run_row(conn, rid)
        row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='merge_branches' "
                           "ORDER BY id LIMIT 1", (rid,)).fetchone()
        branches = json.loads(row[0]) if row else {}
        base = run["base_ref"] or branches.get("base")
        result = "baton/runs/" + rid if run["start_sha"] else branches.get("result")
        branch = conn.execute("SELECT branch_name FROM milestones WHERE run_id=? AND id=?", (rid, mid)).fetchone()[0]
        if not base or not result or not branch or len({base, result, branch}) != 3:
            raise SchemaValidationError("Missing or overlapping merge branches")
        destination = result if intent.path == MergePath.DELIVERY else branch
        if intent.target_ref != "refs/heads/" + destination:
            raise SchemaValidationError("Wrong merge target for this node")

    def _merge_inputs(self, conn: sqlite3.Connection, state: NodeState, path: MergePath,
                      facts: ProgressFacts, *, merged: bool = False) -> str:
        """Read the plan, obligations and outstanding work inside the write transaction.

        What Git has ``merged`` still has to be recorded when someone paused the run or retried the node meanwhile.
        """
        node = state.node
        rid = node.run_id
        task = path == MergePath.TASK
        run = self._find_run_row(conn, rid)
        # Otherwise only settle an admitted milestone writer on its internal branch.
        settling = (run and (merged or path == MergePath.INTERNAL) and run["status"] == RunStatus.PAUSED
                    and conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id=?", (rid,)).fetchone())
        if (not run or run["archived_at"] is not None or not merged and self._cycle_superseded(conn, state.candidate)
                or not settling and run["status"] not in (RunStatus.PENDING, RunStatus.PLANNING, RunStatus.RUNNING)
                or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id=?", (rid,)).fetchone()):
            raise SchemaValidationError("Run cannot advance")
        if task:
            row = conn.execute("SELECT milestone_id, spec_json, status, escalated FROM tasks WHERE run_id=? AND id=?",
                               (rid, node.target_id)).fetchone()
            mid = row["milestone_id"]
            spec = json.loads(row["spec_json"])
            command = spec.get("verify_cmd")
            commands = (command,) if command else ()
            self._scope_policy_event(conn, state, mid)
            if (spec.get("reviewer_role") or row["escalated"]) and not state.review_required:
                raise SchemaValidationError("Planned task review missing")
        else:
            mid = node.target_id
            row = conn.execute("SELECT gate_commands_json, status FROM milestones WHERE run_id=? AND id=?",
                               (rid, mid)).fetchone()
            commands = tuple(json.loads(row["gate_commands_json"]))
            if tuple(self._open_scope_deferrals_in_conn(conn, rid, mid)) != facts.open_deferrals:
                raise SchemaValidationError("Scope deferrals changed")
            self._require_completed_tasks(conn, rid, mid)
        if row["status"] == TaskStatus.PASSED:
            raise SchemaValidationError("Node already completed")
        if path != MergePath.INTERNAL and commands != facts.commands:
            raise SchemaValidationError("Gate commands changed")
        if any(d["milestone_id"] in (None, mid) and (not task or d["task_id"] in (None, node.target_id))
               for d in self._list_open_decisions_in_conn(conn, rid)):
            raise SchemaValidationError("Pending decision prevents merge")
        require_progress(state, path, facts)
        self._require_gate_events(conn, facts)
        if path != MergePath.INTERNAL:
            self._require_review_call(conn, state, mid)
        return mid

    def read_recorded_merge(self, repo: Path, intent: MergeIntent, conn: sqlite3.Connection | None = None):
        """A later hand-back may advance an integrated repair. Verify it again in the completion transaction."""
        from . import git_ops

        handoff_sha = None
        if intent.path == MergePath.INTERNAL:
            node = intent.candidate.node
            with (nullcontext(conn) if conn is not None else self._connect()) as db:
                last = self._query_events_by_kinds(
                    db, node.run_id, ("merge_intent", "manual_handoff_returned"),
                    columns="kind, payload_json", extra_where="milestone_id = ? AND task_id IS NULL AND id > ?",
                    extra_params=(node.target_id, intent.candidate.cycle), order="DESC", limit=1,
                ).fetchone()
                if last and last["kind"] == "manual_handoff_returned":
                    handoff = json.loads(last["payload_json"])
                    if (intent.target_ref != "refs/heads/" + handoff["branch_name"]
                            or not self._cycle_superseded(db, intent.candidate)):
                        raise SchemaValidationError("Unexpected handoff after integration")
                    handoff_sha = handoff["handoff_sha"]
        proof = git_ops.read_merge_facts(repo, intent, allow_descendant=bool(handoff_sha))
        if handoff_sha and (not proof or proof.target_sha != handoff_sha):
            raise SchemaValidationError("Handed-back milestone branch moved")
        return proof, handoff_sha

    def _verify_merge_result(self, conn: sqlite3.Connection, state: NodeState, facts: ProgressFacts,
                             mid: str, expected_sha: str | None = None) -> str:
        from . import git_ops

        intent = state.merge_intent
        if not intent or self._merge_inputs(conn, state, intent.path, facts, merged=True) != mid:
            raise SchemaValidationError("Invalid merge destination")
        rid = state.node.run_id
        self._require_merge_destination(conn, rid, mid, intent)
        repo = Path(self._find_run_row(conn, rid)["repo_path"])
        proof, handoff_sha = self.read_recorded_merge(repo, intent, conn)
        source_sha = proof.result_sha if proof and intent.path == MergePath.INTERNAL else intent.source_sha
        if (not proof or (expected_sha is not None and proof.result_sha != expected_sha)
                or git_ops.resolve_ref_sha(repo, intent.source_ref) != source_sha):
            raise SchemaValidationError("Missing or mismatched merge receipt")
        require_completion(state, facts, intent=intent, result_sha=proof.result_sha,
                           target_sha=proof.target_sha, target_tree=proof.target_tree, handoff_sha=handoff_sha)
        return proof.result_sha

    def finish_internal_merge(self, active: NodeState, integrated: Candidate, *, scoped: bool,
                              preview: NodeState, facts: ProgressFacts) -> NodeState:
        """A scoped round stays open across integrated gate failures and its bounded heals."""
        node = active.node
        intent = active.merge_intent
        with self._write_transaction() as conn:
            if (not intent or intent.path != MergePath.INTERNAL or integrated.tree_sha != intent.expected_tree
                    or self._repair_state(conn, node) != active):
                raise SchemaValidationError("Stale internal merge")
            if (preview.merge_intent != intent or preview.node != node or integrated.node != node
                    or integrated.cycle != active.cycle or integrated.candidate_id == intent.candidate.candidate_id
                    or integrated.base_sha != active.candidate.base_sha):
                raise SchemaValidationError("Integration preview changed")
            self._verify_merge_result(conn, preview, facts, node.target_id, integrated.candidate_sha)
            state = replace(active, merge_intent=None, revision=active.revision + 1)
            if not scoped:
                if state.current_rounds:
                    item = replace(state.current_rounds[-1], output_candidate=integrated)
                    state = apply_round(state, item)
                else:
                    state = replace(state, candidate=integrated, gate_suite=None)
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (state.revision, json.dumps(asdict(state)), node.run_id, node.node_kind, node.target_id))
            self._log_event_in_conn(conn, node.run_id, "milestone_fix_applied", milestone_id=node.target_id,
                                    payload=dict(round=state.repairs_used, commit_sha=integrated.candidate_sha,
                                                 candidate_id=integrated.candidate_id, scoped=scoped,
                                                 source_candidate=asdict(intent.candidate), intent=asdict(intent),
                                                 integrated_candidate=asdict(integrated)))
            return state

    def record_merge_intent(self, state: NodeState, facts: ProgressFacts, intent: MergeIntent,
                            *, active: NodeState | None = None) -> NodeState:
        """Persist once before touching the target ref. A retry must reconcile the existing intent."""
        node = state.node
        task = node.node_kind == "task"
        with self._write_transaction() as conn:
            lean = task and not state.review_required
            expected_state = None if lean else (active or state)
            if self._repair_contract(conn, node.run_id) != Contract.V1 or self._repair_state(conn, node) != expected_state:
                raise SchemaValidationError("Stale merge state")
            if (intent.path == MergePath.INTERNAL) != bool(active):
                raise SchemaValidationError("Internal integration needs active state")
            if active:
                if intent.path != MergePath.INTERNAL or active.merge_intent or active.node != node:
                    raise SchemaValidationError("Invalid active integration")
                expected = (apply_round(active, state.current_rounds[-1]) if active.current_rounds else
                            replace(active, candidate=intent.candidate, gate_suite=None))
                if expected != state:
                    raise SchemaValidationError("Integration does not match active round")
            milestone_id = self._merge_inputs(conn, state, intent.path, facts)
            self._require_merge_destination(conn, node.run_id, milestone_id, intent)
            updated = prepare_merge(state, facts, intent)
            if lean:
                # No repair ledger for ordinary unreviewed work. Keep its intent in the event log.
                from . import git_ops

                repo = Path(self._find_run_row(conn, node.run_id)["repo_path"])
                for row in conn.execute("SELECT payload_json FROM events WHERE run_id=? AND task_id=? "
                                        "AND kind='task_merge_prepared'", (node.run_id, node.target_id)):
                    if not git_ops.merge_pending(repo, decode_state(row[0]).merge_intent):
                        raise SchemaValidationError("Outstanding task merge intent")
                self._log_event_in_conn(conn, node.run_id, "task_merge_prepared", task_id=node.target_id,
                                        milestone_id=milestone_id, payload=asdict(updated))
                return updated
            if active:
                updated = replace(active, merge_intent=intent, revision=active.revision + 1)
            conn.execute("UPDATE review_repair_state SET revision=?, state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (updated.revision, json.dumps(asdict(updated)), node.run_id, node.node_kind, node.target_id))
            self._log_event_in_conn(conn, node.run_id, "merge_intent", payload=asdict(intent),
                                    task_id=node.target_id if task else None, milestone_id=milestone_id)
            return updated

    def drop_merge_intent(self, state: NodeState) -> NodeState:
        """Forget a merge that never happened. An unreviewed task has no ledger: its next record replaces this one."""
        node = state.node
        dropped = replace(state, merge_intent=None, revision=state.revision + 1)
        with self._write_transaction() as conn:
            if self._repair_state(conn, node) not in (None, state):
                raise SchemaValidationError("Stale merge state")
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (dropped.revision, json.dumps(asdict(dropped)), node.run_id, node.node_kind, node.target_id))
        return dropped

    def read_approval(self, binding: ApprovalBinding) -> ApprovalBinding | None:
        """Return only the current, purpose-bound authority. Retry is spent by the resume transaction."""
        node = binding.candidate.node
        with self._connect() as conn:
            conn.execute("BEGIN")
            if self._repair_contract(conn, node.run_id) != Contract.V1:
                return None
            current = self._repair_state(conn, node)
            policy = self._latest_approval_policy_in_conn(conn, node.run_id)
            if (not current or self._cycle_superseded(conn, current.candidate)
                    or current.approval != binding or current.candidate != binding.candidate
                    or current.revision != binding.revision
                    or binding.policy_version != (policy.policy.version if policy else 0)):
                return None
            row = conn.execute(
                "SELECT * FROM run_decisions WHERE decision_id=? AND run_id=? AND decision_kind=? "
                "AND candidate_sha=? AND policy_version=? AND status IN ('consumed','auto_approved')",
                (binding.decision_id, node.run_id, binding.decision_kind,
                 binding.candidate.candidate_sha, binding.policy_version)).fetchone()
            if not row or (row["task_id"] or row["milestone_id"]) != node.target_id or (
                    bool(row["task_id"]) != (node.node_kind == "task")):
                return None
            for event in self._query_events_by_kinds(
                conn, node.run_id, ("human_decision", "auto_approved"),
                columns="payload_json", order="DESC",
            ):
                payload = json.loads(event[0])
                if payload.get("decision_id") != binding.decision_id:
                    continue
                if (payload.get("decision") != "approve" or payload.get("purpose") != binding.purpose
                        or payload.get("source") != "human" and binding.purpose != ApprovalPurpose.SCOPE
                        or payload.get("repair_paths_digest", "") != binding.repair_paths_digest):
                    return None
                return binding
            return None

    def request_repair_paths(self, request: ScopeRequest, mid: str) -> str:
        """Persist the exact missing operations. Ordinary amendment approval cannot authorize them."""
        candidate = request.baseline.candidate
        node = candidate.node
        task = node.node_kind == "task"
        with self._write_transaction() as conn:
            if self._cycle_superseded(conn, candidate):
                raise SchemaValidationError("Superseded scope request")
            current = self._repair_state(conn, node)
            if (any(d["task_id"] == (node.target_id if task else None) and d["milestone_id"] == mid
                    for d in self._list_open_decisions_in_conn(conn, node.run_id))
                    or not current or current.candidate != candidate or not repair_trigger(current) or not request.missing
                    or request.baseline.round != len(current.rounds) + 1
                    or not task and mid != node.target_id
                    or task and not conn.execute("SELECT 1 FROM tasks WHERE run_id=? AND milestone_id=? AND id=?",
                                                (node.run_id, mid, node.target_id)).fetchone()):
                raise SchemaValidationError("Stale repair path request")
            prompt = "Repair requires exact path authorization:\n" + "\n".join(
                f"{p.issue_id} {p.operation} {p.path} — {p.reason}" for p in request.missing)
            return self._open_decision_in_conn(
                conn, node.run_id, "task_scope_amendment" if task else "milestone_amendment", mid,
                node.target_id if task else None, candidate.candidate_sha, prompt=prompt,
                reason="repair_paths", path_request=request,
            )

    def _paths_binding_in_conn(self, conn: sqlite3.Connection, waiting: RunDecision) -> ApprovalBinding | None:
        """The live exact-path binding owned by this decision, if any."""
        if not waiting["candidate_sha"] or not (waiting["task_id"] or waiting["milestone_id"]):
            return None
        node = NodeKey(waiting["run_id"], "task" if waiting["task_id"] else "milestone",
                       waiting["task_id"] or waiting["milestone_id"])
        state = self._repair_state(conn, node)
        binding = state.approval if state else None
        if binding and binding.decision_id == waiting["decision_id"] and binding.purpose == ApprovalPurpose.PATHS:
            return binding
        return None

    @staticmethod
    def _paths_request_in_conn(conn: sqlite3.Connection, run_id: str, decision_id: str,
                               binding: ApprovalBinding) -> dict[str, Any] | None:
        """Read the original request from its opening event. Never accept paths from a client."""
        node = binding.candidate.node
        for row in conn.execute("SELECT task_id, milestone_id, payload_json FROM events WHERE run_id=? "
                                "AND kind='waiting_human_decision' ORDER BY id DESC", (run_id,)):
            payload = json.loads(row["payload_json"])
            if payload.get("decision_id") != decision_id:
                continue
            data = payload.get("repair_paths")
            owner = row["task_id"] if node.node_kind == "task" else row["milestone_id"]
            if (not isinstance(data, dict) or owner != node.target_id
                    or node.node_kind == "milestone" and row["task_id"]
                    or payload.get("purpose") != ApprovalPurpose.PATHS
                    or payload.get("cycle") != binding.candidate.cycle
                    or payload.get("candidate_id") != binding.candidate.candidate_id
                    or payload.get("repair_paths_digest") != binding.repair_paths_digest
                    or _repair_paths_digest(data) != binding.repair_paths_digest
                    or data.get("baseline", {}).get("candidate") != asdict(binding.candidate)):
                return None
            return data
        return None

    def repair_grants(self, node: NodeKey) -> tuple[ExactGrant, ...]:
        """Exact grants a human confirmed for this node's current cycle, re-verified against stored requests."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            return self._grants_in_conn(conn, node)

    def _grants_in_conn(self, conn: sqlite3.Connection, node: NodeKey) -> tuple[ExactGrant, ...]:
        state = self._repair_state(conn, node)
        if (self._repair_contract(conn, node.run_id) != Contract.V1 or not state
                or self._cycle_superseded(conn, state.candidate)):
            return ()
        policy = self._latest_approval_policy_in_conn(conn, node.run_id)
        version = policy.policy.version if policy else 0
        task = node.node_kind == "task"
        grants: list[ExactGrant] = []
        for event in conn.execute(
            "SELECT e.task_id, e.milestone_id, e.payload_json, d.status, d.decision_kind FROM events e "
            "JOIN run_decisions d ON d.decision_id = json_extract(e.payload_json, '$.decision_id') "
            "WHERE e.run_id=? AND e.kind='human_decision' AND d.run_id=e.run_id "
            "AND d.task_id IS e.task_id AND d.milestone_id IS e.milestone_id "
            "AND d.policy_version=? ORDER BY e.id", (node.run_id, version)).fetchall():
            payload = json.loads(event["payload_json"])
            owner = event["task_id"] if task else event["milestone_id"]
            if (owner != node.target_id or not task and event["task_id"]
                    or event["status"] != "consumed" or payload.get("purpose") != ApprovalPurpose.PATHS
                    or payload.get("decision") != "approve" or payload.get("source") != "human"
                    or payload.get("cycle") != state.cycle
                    or not re.fullmatch("[a-f0-9]{64}", str(payload.get("repair_paths_digest", "")))
                    or event["decision_kind"] != ("task_scope_amendment" if task else "milestone_amendment")):
                continue
            candidate = payload.get("candidate_id")
            data = None
            for prior in (state.candidate, *state.superseded_candidates,
                          *(r.input_candidate for r in state.rounds)):
                if prior.candidate_id == candidate and prior.cycle == state.cycle:
                    binding = ApprovalBinding(payload["decision_id"], prior, event["decision_kind"],
                                              ApprovalPurpose.PATHS, 0, 0, payload["repair_paths_digest"])
                    data = self._paths_request_in_conn(conn, node.run_id, payload["decision_id"], binding)
                    break
            if data is None:
                continue
            grants.extend(ExactGrant(node, state.cycle, item["path"], item["operation"], item["issue_id"])
                          for item in data["missing"])
        return tuple(dict.fromkeys(grants))

    def resumed_milestone_feedback(self, state: NodeState, events) -> tuple[dict | None, str]:
        """Replay the cause of this registered round without spending its scope approval again."""
        node, candidate = state.node, state.candidate
        item = registered_dispatch(state)
        bound = dict(cycle=state.cycle, candidate_id=candidate.candidate_id, round=item.round)
        decision = scope = approval = None
        for event in reversed(events):
            if event["milestone_id"] != node.target_id or event["task_id"]:
                continue
            data = json.loads(event["payload_json"])
            if decision and not scope and data.get("decision_kind") == decision:  # only unattended runs name it
                scope = data.get("decision_id")
            if event["kind"] == "role_invoked" and bound.items() <= data.items() and data.get("attempt") == 1:
                decision = data.get("decision_kind")
                scope = data.get("scope_decision_id")
            elif decision == "gate" and event["kind"] == "milestone_gate_failed":
                if not data or bound == data:  # nor do attended runs bind this event
                    return None, "Milestone mechanical gate FAILED:\n" + event["message"]
                break
            elif decision == "milestone_amendment" and scope and data.get("decision_id") == scope:
                if event["kind"] in ("human_decision", "auto_approved"):
                    expected = dict(decision="approve", purpose=ApprovalPurpose.SCOPE, decision_kind=decision,
                                    candidate_sha=candidate.candidate_sha)
                    if not expected.items() <= data.items():
                        break
                    approval = dict(decision="approve", note=data["note"].strip(), source=data["source"])
                elif approval and event["kind"] == "waiting_human_decision":
                    return dict(approval, prior_reason=event["message"].strip()), ""
        raise SchemaValidationError("Missing registered milestone repair feedback")

    def reopen_amendment(self, state: NodeState) -> NodeState:
        """The plan change of the last review was never written. It is due again, and so is the last answer about it."""
        node, revision, review = state.node, state.revision + 1, state.reviews[-1].review
        with self._write_transaction() as conn:
            if self._repair_state(conn, node) != state:
                raise SchemaValidationError("Stale milestone amendment")
            row = conn.execute(  # the same words: an earlier review of this commit may have asked for something else
                "SELECT decision_id, policy_version FROM run_decisions AS d WHERE run_id=? AND milestone_id=? AND task_id IS NULL "
                "AND decision_kind='milestone_amendment' AND candidate_sha=? AND EXISTS (SELECT 1 FROM events WHERE run_id=d.run_id "
                "AND kind='waiting_human_decision' AND message=? AND json_extract(payload_json,'$.decision_id')=d.decision_id) "
                "ORDER BY d.rowid DESC LIMIT 1",
                (node.run_id, node.target_id, state.candidate.candidate_sha, review.escalate_reason or review.summary)).fetchone()
            due = replace(
                state, revision=revision,
                pending=Pending("amendment", replace(review.request, candidate=state.candidate)),
                approval=row and ApprovalBinding(row["decision_id"], state.candidate, "milestone_amendment",
                                                 ApprovalPurpose.SCOPE, row["policy_version"], revision))
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (revision, json.dumps(asdict(due)), node.run_id, node.node_kind, node.target_id))
        return due

    def milestone_amendment(self, state: NodeState, prompt: str, *, changes_rfc: bool | None = None) -> bool:
        """Return True only for a policy-authorized, ordinary amendment of this candidate."""
        rid, mid = state.node.run_id, state.node.target_id
        with self._write_transaction() as conn:
            run = self._require_decision_run(conn, rid)
            if (state.node.node_kind != "milestone" or self._repair_state(conn, state.node) != state
                    or not state.pending or state.pending.kind != "amendment"
                    or self._list_open_decisions_in_conn(conn, rid)):
                raise SchemaValidationError("Stale milestone amendment")
            policy = self._latest_approval_policy_in_conn(conn, rid)
            previous = conn.execute("SELECT status FROM milestones WHERE run_id=? AND id=?", (rid, mid)).fetchone()
            reason = refused = None
            asked = state.approval and state.approval.purpose == ApprovalPurpose.SCOPE and dict(  # the same question again
                run_id=rid, decision_id=state.approval.decision_id)
            if asked:  # the policy does not overrule a person
                refused = conn.execute(
                    "SELECT 1 FROM events WHERE run_id=:run_id AND kind='human_decision' AND "
                    "json_extract(payload_json,'$.decision_id')=:decision_id AND "
                    "json_extract(payload_json,'$.decision')='reject'", asked).fetchone()
            if read_snapshot(conn, rid):
                reason = "plan_only" if changes_rfc is False else "rfc_change" if changes_rfc is True else "rfc_unknown"
                reason = asked and self._opening_reason(conn, asked) or reason
            key = self._open_decision_in_conn(conn, rid, "milestone_amendment", mid, None,
                                             state.candidate.candidate_sha, prompt=prompt, reason=reason)
            if (refused or reason in ("rfc_change", "rfc_unknown") or not policy
                    or "milestone_amendment" in policy.policy.gates or state.unresolved
                    or state.repairs_used >= state.repair_limit or run["status"] == RunStatus.PAUSED):
                return False
            decision, = self._list_open_decisions_in_conn(conn, rid)
            if decision["decision_id"] != key:
                raise SchemaValidationError("Unexpected amendment decision")
            self._consume_decision_in_conn(conn, decision, "approve", "", source="policy", now=time.time(),
                                           policy_event_id=policy.event_id)
            conn.execute("UPDATE runs SET status=?, human_prompt=? WHERE id=?", (run["status"], run["human_prompt"], rid))
            conn.execute("UPDATE milestones SET status=? WHERE run_id=? AND id=?", (previous[0], rid, mid))
            return True

    @staticmethod
    def _opening_reason(conn: sqlite3.Connection, waiting: RunDecision) -> str | None:
        for row in conn.execute("SELECT payload_json FROM events WHERE run_id=? "
                                "AND kind='waiting_human_decision' ORDER BY id DESC", (waiting["run_id"],)):
            data = json.loads(row[0])
            if data.get("decision_id") == waiting["decision_id"]:
                return data.get("reason")
        return None

    def _requires_rfc_confirmation(self, conn: sqlite3.Connection, waiting: RunDecision) -> bool:
        return (waiting["decision_kind"] == "milestone_amendment" and read_snapshot(conn, waiting["run_id"]) is not None
                and self._opening_reason(conn, waiting) != "plan_only")

    def open_decision(
        self, run_id: str, kind: DecisionKind, milestone_id: str | None, task_id: str | None,
        candidate_sha: str | None, *, prompt: str | None = None, duration_sec: float | None = None,
        reason: str | None = None, details: dict[str, Any] | None = None,
    ) -> str:
        """Publish a decision, its waiting states, and its opening event in one transaction.

        The opening event carries optional reason and remediation details.
        """
        with self._write_transaction() as conn:
            return self._open_decision_in_conn(
                conn, run_id, kind, milestone_id, task_id, candidate_sha, prompt=prompt, duration_sec=duration_sec,
                reason=reason, details=details,
            )

    def _open_decision_in_conn(
        self, conn: sqlite3.Connection, run_id: str, kind: DecisionKind, milestone_id: str | None,
        task_id: str | None, candidate_sha: str | None, *, prompt: str | None,
        duration_sec: float | None = None, reason: str | None = None, details: dict[str, Any] | None = None,
        path_request: ScopeRequest | None = None,
    ) -> str:
        if kind not in get_args(DecisionKind):
            raise ValueError(f"Unknown decision kind: {kind!r}")
        run = self._require_decision_run(conn, run_id)
        if reason == rs.ERROR_UNSATISFIABLE:
            prompt = "当前没有符合职责分离要求的模型。请改派评审模型、申请单次豁免、重做或中止。"
        if run["status"] in _TERMINAL_RUN_STATUSES:
            raise RunTerminalError(run_id, run["status"])
        if run["status"] == RunStatus.READY_FOR_FINAL_GATE.value:
            raise ValueError(f"Run {run_id} is {run['status']}; use finalize instead")
        policy = self._latest_approval_policy_in_conn(conn, run_id)
        now = time.time()
        waiting = RunDecision(
            decision_id=uuid.uuid4().hex, run_id=run_id, decision_kind=kind, milestone_id=milestone_id,
            task_id=task_id, candidate_sha=candidate_sha, policy_version=policy.policy.version if policy else 0,
            status="open", created_at=now, consumed_at=None, source="engine",
        )
        conn.execute(
            "INSERT INTO run_decisions (decision_id, run_id, decision_kind, milestone_id, task_id, candidate_sha, "
            "policy_version, status, created_at, consumed_at, source) VALUES "
            "(:decision_id, :run_id, :decision_kind, :milestone_id, :task_id, :candidate_sha, :policy_version, "
            ":status, :created_at, :consumed_at, :source)", waiting,
        )
        if task_id is not None:
            task_fields: dict[str, Any] = {"status": TaskStatus.WAITING_HUMAN}
            if prompt is not None:
                task_fields["last_error"] = prompt
            if duration_sec is not None:
                task_fields["duration_sec"] = duration_sec
            self._update_task_in_conn(conn, run_id, task_id, **task_fields)
        elif milestone_id is not None and kind != "milestone_signoff":
            conn.execute(
                "UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND id = ?",
                (TaskStatus.WAITING_HUMAN.value, now, run_id, milestone_id),
            )
        conn.execute(
            "UPDATE runs SET status = ?, human_prompt = COALESCE(?, human_prompt) WHERE id = ? AND status != ? "
            "AND NOT EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id)",
            (RunStatus.WAITING_HUMAN.value, prompt, run_id, RunStatus.PAUSED.value),
        )
        payload = self._waiting_decision_payload(waiting)
        if (task_id or milestone_id) and candidate_sha:
            node = NodeKey(run_id, "task" if task_id else "milestone", task_id or milestone_id)
            current = self._repair_state(conn, node)
            if current and current.candidate.candidate_sha == candidate_sha:
                if (current.approval and current.approval.purpose == ApprovalPurpose.PATHS
                        and conn.execute("SELECT 1 FROM run_decisions WHERE decision_id=? AND status='open'",
                                         (current.approval.decision_id,)).fetchone()):
                    raise ValueError("Resolve pending path request first")
                purpose = {
                    "task_scope_amendment": ApprovalPurpose.SCOPE, "milestone_amendment": ApprovalPurpose.SCOPE,
                    "merge_conflict": ApprovalPurpose.CONFLICT, "milestone_signoff": ApprovalPurpose.MILESTONE,
                }.get(kind)
                if kind == "general" and (reason == "review_only" or (
                        reason == rs.ERROR_UNSATISFIABLE and current.pending
                        and current.pending.kind in ("review", "review_wait"))):
                    purpose = ApprovalPurpose.REVIEW_RETRY
                if (kind == "general" and reason == "auth_expired" and details and current.pending
                        and details.get("review_id") == current.pending.request.review_id):
                    purpose = ApprovalPurpose.REVIEW_AUTH
                if (current.pending and current.pending.kind == "review_wait"
                        and purpose != ApprovalPurpose.REVIEW_RETRY):
                    raise ValueError("Resolve pending review decision first")
                if purpose:
                    digest = ""
                    if path_request:
                        purpose = ApprovalPurpose.PATHS
                        data = asdict(path_request)
                        digest = _repair_paths_digest(data)
                        payload.update(repair_paths=data, repair_paths_digest=digest)
                    binding = ApprovalBinding(waiting["decision_id"], current.candidate, kind, purpose,
                                              waiting["policy_version"], current.revision + 1, digest)
                    payload.update(purpose=purpose, cycle=current.cycle, candidate_id=current.candidate.candidate_id)
                    if purpose == ApprovalPurpose.REVIEW_RETRY:
                        # Publish the pending request together with its decision.
                        if not current.pending:
                            raise SchemaValidationError("Missing review request")
                        if current.pending.kind == "review_wait":
                            payload["previous_decision_id"] = current.pending.decision_id
                        current = replace(current, pending=Pending("review_wait", current.pending.request,
                                                                   binding.decision_id))
                    updated = replace(current, approval=binding, revision=binding.revision)
                    cursor = conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                                          "WHERE run_id=? AND node_kind=? AND target_id=? AND revision=?",
                                          (updated.revision, json.dumps(asdict(updated)), run_id, node.node_kind,
                                           node.target_id, current.revision))
                    if cursor.rowcount != 1:
                        raise SchemaValidationError("Repair revision update failed")
        if reason == rs.ERROR_UNSATISFIABLE:
            payload["options"] = [option for option in rs.OPTIONS
                                  if option != "waive_once" or payload.get("purpose") == ApprovalPurpose.REVIEW_RETRY]
            self._log_event_in_conn(conn, run_id, reason, task_id=task_id, milestone_id=milestone_id,
                                    message=prompt, payload=payload)
        if reason:
            payload["reason"] = reason
            if details:
                payload.update((key, details[key]) for key in DECISION_DETAIL_KEYS if key in details)
        self._log_event_in_conn(
            conn, run_id, "waiting_human_decision", task_id=task_id, milestone_id=milestone_id,
            message=prompt or "Human decision required", payload=payload,
        )
        return waiting["decision_id"]

    @staticmethod
    def _waiting_decision_payload(waiting: RunDecision) -> dict[str, Any]:
        payload = dict(waiting)
        if waiting["decision_kind"] == "milestone_signoff":
            payload["commit_sha"] = waiting["candidate_sha"]
        return payload

    def set_waiting_human_prompt(self, run_id: str, prompt: str) -> None:
        """Summarize concurrent task blockers without changing the run status."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET human_prompt = ?, updated_at = ? WHERE id = ? AND status = ?",
                (prompt, time.time(), run_id, RunStatus.WAITING_HUMAN.value),
            )

    @staticmethod
    def _list_open_decisions_in_conn(conn: sqlite3.Connection, run_id: str) -> list[RunDecision]:
        rows = conn.execute(
            "SELECT d.* FROM run_decisions d JOIN runs r ON r.id = d.run_id "
            "WHERE d.run_id = ? AND d.status = 'open' AND r.archived_at IS NULL ORDER BY d.created_at, d.rowid",
            (run_id,),
        )
        return [cast(RunDecision, dict(row)) for row in rows]

    def list_open_decisions(self, run_id: str) -> list[RunDecision]:
        """Return the run's currently actionable decision records in opening order."""
        with self._connect() as conn:
            if self._find_run_row(conn, run_id) is None:
                return []
            return self._list_open_decisions_in_conn(conn, run_id)

    def waiting_decision_payloads(self, run_id: str) -> dict[str, dict[str, Any]]:
        """Read the immutable opening event for each decision, keyed by decision ID, with its question as `prompt`."""
        with self._connect() as conn:
            return self._waiting_payloads_in_conn(conn, run_id)

    @staticmethod
    def _waiting_payloads_in_conn(conn: sqlite3.Connection, run_id: str) -> dict[str, dict[str, Any]]:
        rows = conn.execute(
            "SELECT message, payload_json FROM events WHERE run_id = ? AND kind = 'waiting_human_decision' ORDER BY id",
            (run_id,),
        )
        payloads: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            if decision_id := payload.get("decision_id"):
                payloads[decision_id] = {**payload, "prompt": row["message"]}
        return payloads

    def _require_decision_run(self, conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
        run = self._find_run_row(conn, run_id)
        if run is None:
            raise ValueError(f"Run '{run_id}' not found")
        if run["archived_at"] is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        return run

    @staticmethod
    def _decision_state(
        run: sqlite3.Row, snapshot: ApprovalPolicySnapshot | None, decisions: list[RunDecision],
        expected_policy_version: int | None = None,
    ) -> DecisionState:
        state: DecisionState = {
            "run_status": run["status"], "policy_version": snapshot.policy.version if snapshot else 0,
            "approval_policy": snapshot.policy.to_dict() if snapshot else None, "open_decisions": decisions,
        }
        if expected_policy_version is not None and expected_policy_version != state["policy_version"]:
            raise DecisionConflictError("Approval policy version has changed", state)
        return state

    def get_decision_state(self, run_id: str) -> DecisionState | None:
        """Read the policy and open decisions from the same SQLite snapshot."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            run = self._find_run_row(conn, run_id)
            if run is None:
                return None
            return self._decision_state(
                run, self._latest_approval_policy_in_conn(conn, run_id), self._list_open_decisions_in_conn(conn, run_id),
            )

    @staticmethod
    def _waiting_payloads_by_run_in_conn(
        conn: sqlite3.Connection, run_ids: Sequence[str],
    ) -> dict[str, dict[str, dict[str, Any]]]:
        unique_ids = tuple(dict.fromkeys(str(rid) for rid in run_ids))
        if not unique_ids:
            return {}
        placeholders = ", ".join("?" for _ in unique_ids)
        by_run: dict[str, dict[str, dict[str, Any]]] = {rid: {} for rid in unique_ids}
        for row in conn.execute(
            f"SELECT run_id, message, payload_json FROM events "
            f"WHERE run_id IN ({placeholders}) AND kind = 'waiting_human_decision' ORDER BY id",
            unique_ids,
        ):
            payload = json.loads(row["payload_json"])
            if decision_id := payload.get("decision_id"):
                by_run[str(row["run_id"])][decision_id] = {**payload, "prompt": row["message"]}
        return by_run

    @staticmethod
    def _decision_states_in_conn(
        conn: sqlite3.Connection, runs_by_id: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, DecisionState]:
        if not runs_by_id:
            return {}
        found_ids = tuple(runs_by_id.keys())
        found_ph = ", ".join("?" for _ in found_ids)
        policies: dict[str, ApprovalPolicySnapshot] = {}
        for row in conn.execute(
            f"SELECT run_id, id, payload_json FROM events "
            f"WHERE run_id IN ({found_ph}) AND kind = 'approval_policy_updated' ORDER BY id DESC",
            found_ids,
        ):
            rid = str(row["run_id"])
            policy = ApprovalPolicy.from_dict(json.loads(row["payload_json"]))
            existing = policies.get(rid)
            if existing is None or policy.version > existing.policy.version:
                policies[rid] = ApprovalPolicySnapshot(policy, row["id"])
        decisions_by_run: dict[str, list[RunDecision]] = {rid: [] for rid in found_ids}
        for row in conn.execute(
            f"SELECT d.* FROM run_decisions d JOIN runs r ON r.id = d.run_id "
            f"WHERE d.run_id IN ({found_ph}) AND d.status = 'open' AND r.archived_at IS NULL "
            "ORDER BY d.created_at, d.rowid",
            found_ids,
        ):
            decisions_by_run[str(row["run_id"])].append(cast(RunDecision, dict(row)))
        return {
            rid: StateStore._decision_state(cast(sqlite3.Row, run), policies.get(rid), decisions_by_run[rid])
            for rid, run in runs_by_id.items()
        }

    def get_decision_states(self, run_ids: Sequence[str]) -> dict[str, DecisionState]:
        """Read policy and open decisions for multiple runs in one SQLite snapshot."""
        unique_ids = tuple(dict.fromkeys(str(rid) for rid in run_ids))
        if not unique_ids:
            return {}
        placeholders = ", ".join("?" for _ in unique_ids)
        with self._connect() as conn:
            conn.execute("BEGIN")
            run_rows = conn.execute(
                f"SELECT id, status FROM runs WHERE id IN ({placeholders}) "
                "AND (? IS NULL OR repo_path = ?)",
                (*unique_ids, self.workspace, self.workspace),
            ).fetchall()
            if not run_rows:
                return {}
            return self._decision_states_in_conn(conn, {str(r["id"]): r for r in run_rows})

    def _check_implicit_answer(
        self, conn: sqlite3.Connection, run: sqlite3.Row, task_id: str | None, observed_event_id: int | None,
        decisions: list[RunDecision],
    ) -> None:
        """An answer without an ID must not follow a changing question while it waits."""
        if observed_event_id is not None and self._query_events_by_kinds(
            conn, run["id"], ("waiting_human_decision", "human_decision", "auto_approved"),
            columns="1", extra_where="id > ? AND (? IS NULL OR task_id = ?)",
            extra_params=(observed_event_id, task_id, task_id), order=None, limit=1,
        ).fetchone():
            raise DecisionConflictError(
                "Pending decisions changed. Refresh and select a decision_id.",
                self._decision_state(run, self._latest_approval_policy_in_conn(conn, run["id"]), decisions))

    @staticmethod
    def _has_waiting_tasks(conn: sqlite3.Connection, run_id: str, task_id: str | None = None) -> bool:
        return conn.execute(
            "SELECT 1 FROM tasks WHERE run_id=? AND status=? AND (? IS NULL OR id=?) LIMIT 1",
            (run_id, TaskStatus.WAITING_HUMAN.value, task_id, task_id),
        ).fetchone() is not None

    @staticmethod
    def _executor_or_stop_pending(conn: sqlite3.Connection, run_id: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM run_stop_requests WHERE run_id = ? "
            "UNION ALL SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id, run_id),
        ).fetchone() is not None

    @staticmethod
    def _read_idempotent_response(
        conn: sqlite3.Connection, run_id: str, key: str | None, response_field: str,
    ) -> dict[str, Any] | None:
        if key is None:
            return None
        validate_idempotency_key(key)
        row = conn.execute(
            "SELECT response_json FROM run_resolve_idempotency WHERE run_id = ? AND idempotency_key = ?",
            (run_id, key),
        ).fetchone()
        if row is None:
            return None
        response = json.loads(row["response_json"])
        if response_field not in response:
            raise ValueError("idempotency_key was used for a different operation")
        return response

    @staticmethod
    def _save_idempotent_response(
        conn: sqlite3.Connection, run_id: str, key: str | None, response: object,
    ) -> None:
        if key is not None:
            conn.execute(
                "INSERT INTO run_resolve_idempotency (run_id, idempotency_key, response_json) VALUES (?, ?, ?)",
                (run_id, key, json.dumps(response, ensure_ascii=False)),
            )

    def _resolution_receipt(self, run_id: str, key: str | None) -> dict[str, Any] | None:
        """Skip probes for an already answered request. The write transaction checks the key again."""
        if key is None:
            return None
        with self._connect() as conn:
            if self._find_run_row(conn, run_id):
                return self._read_idempotent_response(conn, run_id, key, "run_status")
        return None

    def _replay_resolution(
        self, conn: sqlite3.Connection, run_id: str, key: str | None,
    ) -> ResolveDecisionResult | None:
        self._require_decision_run(conn, run_id)
        replay = self._read_idempotent_response(conn, run_id, key, "run_status")
        if replay is not None:
            replay.pop("daemon_launch", None)
            replay.pop("decision_id", None)
        return cast(ResolveDecisionResult | None, replay)

    def _refresh_policy_binding(self, conn: sqlite3.Connection, waiting: RunDecision, version: int) -> bool:
        """Rebind an unchanged wait or live ordinary approval. Return eligibility for same-kind approval."""
        if not waiting["candidate_sha"] or not (waiting["task_id"] or waiting["milestone_id"]):
            return True
        node = NodeKey(waiting["run_id"], "task" if waiting["task_id"] else "milestone",
                       waiting["task_id"] or waiting["milestone_id"])
        state = self._repair_state(conn, node)
        if not state:
            return True
        binding = state.approval
        if (self._cycle_superseded(conn, state.candidate)
                or not binding or binding.decision_id != waiting["decision_id"]
                or waiting["status"] != "open" and binding.purpose != ApprovalPurpose.SCOPE
                or state.candidate != binding.candidate or state.revision != binding.revision
                or waiting["candidate_sha"] != binding.candidate.candidate_sha
                or waiting["decision_kind"] != binding.decision_kind
                or binding.policy_version != waiting["policy_version"] or binding.policy_version != version):
            return False
        revised = replace(binding, policy_version=version + 1, revision=state.revision + 1)
        state = replace(state, revision=revised.revision, approval=revised)
        conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                     "WHERE run_id=? AND node_kind=? AND target_id=?",
                     (state.revision, json.dumps(asdict(state)), node.run_id, node.node_kind, node.target_id))
        conn.execute("UPDATE run_decisions SET policy_version=? WHERE decision_id=? AND policy_version=?",
                     (version + 1, waiting["decision_id"], version))
        waiting["policy_version"] = version + 1
        self._log_event_in_conn(conn, node.run_id, "decision_policy_refreshed",
                                task_id=waiting["task_id"], milestone_id=waiting["milestone_id"],
                                payload=dict(decision_id=binding.decision_id, purpose=binding.purpose,
                                             cycle=state.cycle, candidate_id=state.candidate.candidate_id,
                                             previous_version=version, policy_version=version + 1,
                                             status=waiting["status"]))
        # A file request remains open. Only its owning node can authorize that exact digest.
        return binding.purpose != ApprovalPurpose.PATHS

    def _matches_review_wait(self, conn: sqlite3.Connection, state: NodeState | None, item: Mapping[str, Any]) -> bool:
        pending = self._unanswered(conn, state)
        if (not state or not pending or pending.kind != "review_wait" or pending.decision_id != item["decision_id"]
                or pending.request.candidate != state.candidate or state.candidate.candidate_sha != item["candidate_sha"]):
            return False
        return state.approval == ApprovalBinding(item["decision_id"], state.candidate, "general",
                                                 ApprovalPurpose.REVIEW_RETRY, item["policy_version"], state.revision)

    def _can_reopen_task_review(self, conn: sqlite3.Connection, item: RunDecision, milestone_id: str | None) -> bool:
        """The scheduler reopens unanswered task reviews from the same candidate on retry."""
        run_id, tid = item["run_id"], item["task_id"]
        if (not tid or item["milestone_id"] != milestone_id or item["decision_kind"] != "general"
                or self._opening_reason(conn, item) not in (rs.ERROR_UNSATISFIABLE, "review_only")):
            return False
        state = self._repair_state(conn, NodeKey(run_id, "task", tid))
        return self._matches_review_wait(conn, state, item) and conn.execute(
            "SELECT 1 FROM tasks WHERE run_id=? AND id=? AND milestone_id=? AND status='WAITING_HUMAN'",
            (run_id, tid, milestone_id)).fetchone() is not None

    def resolve_decision(
        self, run_id: str, decision: str, note: str = "", *, decision_id: str | None = None,
        expected_policy_version: int | None = None, idempotency_key: str | None = None,
        auto_approve_same_kind: bool = False, source: DecisionSource | None = None, task_id: str | None = None,
        require_idle_executor: bool = False, repair_paths_digest: str | None = None, review_model: str | None = None,
        observed_event_id: int | None = None,
    ) -> ResolveDecisionResult:
        """Settle a decision against the current policy and cache the transaction's response.

        An exact path request is approved only by a human who names the decision, the policy
        version, an idempotency key and the digest of the stored request. ``reassign_reviewer``
        needs the ``review_model`` that takes over; it is put on the node with the same commit.
        ``source`` says who answers. Left out, as MCP does, it counts as a person except for the one-time waiver.
        """
        if decision == "waive_once" and (source != "human" or auto_approve_same_kind or decision_id is None):
            self.log_event(run_id, "review_separation_waive_rejected", actor="engine",
                           payload=dict(decision_id=decision_id, source=source,
                                        auto_approve_same_kind=auto_approve_same_kind))
            raise ValueError("Only an explicit human decision with decision_id can waive review separation")
        source = source or "human"
        _validate_policy_version(expected_policy_version)
        named = decision_id is not None
        if idempotency_key is not None:
            validate_idempotency_key(idempotency_key)
        with self._write_transaction() as conn:
            replay = self._replay_resolution(conn, run_id, idempotency_key)
            if replay is not None:
                return replay

            self._reap_stale_locks_in_conn(conn)
            current = self._require_decision_run(conn, run_id)
            snapshot = self._latest_approval_policy_in_conn(conn, run_id)
            open_decisions = self._list_open_decisions_in_conn(conn, run_id)
            self._check_implicit_answer(conn, current, task_id, observed_event_id, open_decisions)
            state = self._decision_state(current, snapshot, open_decisions, expected_policy_version)
            version = state["policy_version"]
            selectable = open_decisions
            if task_id is not None:
                selectable = [item for item in open_decisions if item["task_id"] == task_id]
            if decision_id is None and len(selectable) == 1:
                decision_id = selectable[0]["decision_id"]
            target = next((item for item in selectable if item["decision_id"] == decision_id), None)
            if target is None:
                message = "Select an open decision_id" if decision_id is None else f"Decision {decision_id} is no longer open"
                raise DecisionConflictError(message, state)
            status = current["status"]
            if status in _TERMINAL_RUN_STATUSES:
                raise RunTerminalError(run_id, status)
            if status == RunStatus.READY_FOR_FINAL_GATE.value:
                raise ValueError(f"Run {run_id} is {status}; use finalize instead of resolve")
            separation_action = None
            if (choices := self._check_separation_choice(conn, target, decision, source)) is not None:
                _, blocked = choices
                if decision == "abort" and len(open_decisions) > 1 and not all(
                        self._can_reopen_task_review(conn, item, target["milestone_id"]) for item in open_decisions):
                    raise ValueError("请先处理其他待办，再中止运行。")
                if decision == "reassign_reviewer":
                    self._reassign_reviewer(conn, target, review_model, blocked)
                separation_action = decision
                decision = "reject" if decision == "abort" else "approve"
            if decision not in ("approve", "reject", "revise"):
                raise ValueError(f"Unknown human decision: {decision!r}")
            if source not in get_args(DecisionSource):
                raise ValueError(f"Unknown decision source: {source!r}")
            kind = target["decision_kind"]
            if auto_approve_same_kind and (decision != "approve" or kind not in _POLICY_DECISION_KINDS):
                raise ValueError(f"auto_approve_same_kind requires approval of a policy decision, got {kind!r}")
            gates = snapshot.policy.gates if snapshot else ALLOWED_APPROVAL_GATES
            if source == "policy_apply" and (decision != "approve" or kind not in _POLICY_DECISION_KINDS or kind in gates):
                raise ValueError(f"Current policy does not allow applying automatic approval to {kind!r}")
            if require_idle_executor and self._executor_or_stop_pending(conn, run_id):
                raise ActiveRunError(f"Run {run_id} is stopping or still has an executor")
            if self._paths_binding_in_conn(conn, target) and decision == "approve" and (
                    not named or expected_policy_version is None or idempotency_key is None
                    or source != "human" or auto_approve_same_kind or repair_paths_digest is None):
                raise ValueError("Exact path approval requires a human, decision_id, expected_policy_version, "
                                 "idempotency_key and repair_paths_digest")

            now = time.time()
            v1_update = auto_approve_same_kind and self._repair_contract(conn, run_id) == Contract.V1
            if auto_approve_same_kind:
                new_gates = tuple(gate for gate in gates if gate != kind)
                policy = ApprovalPolicy(new_gates, derive_preset(new_gates), version + 1, "run_ephemeral", "explicit")
                if v1_update:
                    # A policy revision applies to the whole run. Refresh other waits without
                    # consuming them, including review-only decisions and exact-path requests.
                    eligible = {d["decision_id"] for d in open_decisions
                                if self._refresh_policy_binding(conn, d, version)}
                    if decision_id not in eligible:
                        raise ValueError("Cannot automatically approve paths or stale scope")
                    settled = conn.execute(
                        "SELECT * FROM run_decisions WHERE run_id=? AND policy_version=? "
                        "AND status IN ('consumed','auto_approved') "
                        "AND decision_kind IN ('task_scope_amendment','milestone_amendment')",
                        (run_id, version)).fetchall()
                    for row in settled:
                        self._refresh_policy_binding(conn, cast(RunDecision, dict(row)), version)
                    policy_event_id = self._log_approval_policy_in_conn(conn, run_id, policy)
            payload = self._consume_decision_in_conn(
                conn, target, decision, note, source=source, now=now,
                policy_event_id=snapshot.event_id if source == "policy_apply" and snapshot else None,
                repair_paths_digest=repair_paths_digest, separation_action=separation_action,
            )
            if auto_approve_same_kind:
                if not v1_update:
                    policy_event_id = self._log_approval_policy_in_conn(conn, run_id, policy)
                for sibling in open_decisions:
                    if sibling["decision_id"] != decision_id and sibling["decision_kind"] == kind:
                        if v1_update and sibling["decision_id"] not in eligible:
                            continue
                        self._consume_decision_in_conn(
                            conn, sibling, "approve", "", source="policy", now=now, policy_event_id=policy_event_id,
                        )

            if separation_action == "abort" and len(open_decisions) > 1:
                # Withdraw the cards only. No decision or permission is recorded for another task.
                deferred = [d["decision_id"] for d in open_decisions if d["decision_id"] != decision_id]
                conn.executemany("UPDATE run_decisions SET status='consumed', consumed_at=? WHERE decision_id=?",
                                 [(now, other) for other in deferred])
                payload["deferred_review_decision_ids"] = deferred
            remaining = len(self._list_open_decisions_in_conn(conn, run_id))
            should_start = False
            if separation_action:
                payload["separation_action"] = separation_action
                self._log_event_in_conn(conn, run_id, "review_separation_resolved", actor="human", payload=payload)
            if separation_action == "abort":
                status = RunStatus.FAILED.value
            elif decision != "approve":
                status = RunStatus.PAUSED.value
            elif status != RunStatus.PAUSED.value:
                if remaining or self._has_waiting_tasks(conn, run_id):
                    status = RunStatus.WAITING_HUMAN.value
                elif not self._executor_or_stop_pending(conn, run_id):
                    conflict = self._conflicting_run(conn, current)
                    if conflict:
                        raise ActiveRunError(f"Repository already has active run {conflict}")
                    status = RunStatus.RUNNING.value
                    should_start = True
            finished_at = now if separation_action == "abort" else current["finished_at"]
            conn.execute(
                "UPDATE runs SET human_decision = ?, status = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), status, now, finished_at, run_id),
            )
            if separation_action == "abort":
                self._fail_running_milestones(conn)
            response = ResolveDecisionResult(
                run_status=status, remaining_open_decisions=remaining, should_start_daemon=should_start,
            )
            self._save_idempotent_response(conn, run_id, idempotency_key, dict(response, decision_id=decision_id))
            return response

    def _reassign_reviewer(
        self, conn: sqlite3.Connection, waiting: RunDecision, spec: str | None, blocked: Sequence[str],
    ) -> None:
        """Put the chosen reviewer on the node. Continuing without a new one would only open the decision again."""
        from . import diagnosis, model_catalog  # diagnosis imports this module

        provider, _, model = (spec or "").partition(":")
        if not model or rs.identity_key(provider, model, models=model_catalog.BUNDLED_MODELS) in blocked:
            raise ValueError(f"Choose another review model. These may not review it: {', '.join(blocked)}")
        run_id, task_id, milestone_id = waiting["run_id"], waiting["task_id"], waiting["milestone_id"]
        kind, target = ("task", task_id) if task_id else ("milestone", milestone_id)
        events = [dict(row) for row in conn.execute(
            "SELECT kind, payload_json FROM events WHERE run_id = ? AND kind = 'node_model_updated' ORDER BY id", (run_id,))]
        kept = diagnosis.node_models(events, kind, target)
        models = {key: getattr(kept, key) for key in diagnosis.NODE_MODEL_FIELDS[kind]} | {"review_model": spec}
        self._log_event_in_conn(conn, run_id, "node_model_updated", actor="human", task_id=task_id, milestone_id=milestone_id,
                                message=f"{target} review model set to {spec}",
                                payload={"node_kind": kind, "target_id": target, **models})

    @staticmethod
    def _launch_event(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        return StateStore._query_events_by_kinds(
            conn, run_id,
            ("human_decision", "auto_approved", "run_resumed", "daemon_spawned",
             "recovery_accepted", "milestone_recovery_accepted"),
            columns="id, kind, payload_json", order="DESC", limit=1,
        ).fetchone()

    def latest_launch_event_id(self, run_id: str) -> int | None:
        with self._connect() as conn:
            event = self._launch_event(conn, run_id)
            return event["id"] if event else None

    def launch_after_resolution(
        self, run_id: str, spawn: Callable[[], int], *, idempotency_key: str | None,
        decision_id: str | None = None, event_id: int | None = None, deferred: bool = False,
        manual_resume: bool = False,
    ) -> ResolveDaemonResult:
        """Serialize the detached spawn against pause, stop, executor claims, and keyed retries."""
        launch_error = None
        with self._write_transaction() as conn:
            cached = self._read_idempotent_response(conn, run_id, idempotency_key, "run_status")
            if cached is not None:
                if "daemon_launch" in cached:
                    return ResolveDaemonResult(*cached["daemon_launch"])
                # Legacy waits without a card use the exact answer event instead.
                original, event = cached.get("decision_id"), cached.get("launch_event_id")
                if (not (original or event) or decision_id is not None and decision_id != original
                        or event_id is not None and event_id != event):
                    return ResolveDaemonResult(None, cached["run_status"])
                decision_id, event_id = original, event

            self._reap_stale_locks_in_conn(conn)
            run = self._require_decision_run(conn, run_id)
            result = ResolveDaemonResult(None, run["status"])
            # A CLI continuation can reach the launch transaction before the
            # original caller. Only the first may dispatch this approval.
            latest = self._launch_event(conn, run_id)
            if (
                run["status"] == RunStatus.RUNNING.value
                and (not latest or latest["kind"] != "daemon_spawned")
                and (event_id is None or latest and latest["id"] == event_id)
                and (decision_id is None or (
                    latest and latest["kind"] in ("human_decision", "auto_approved")
                    and json.loads(run["human_decision"] or "{}").get("decision_id") == decision_id))
                and not self._executor_or_stop_pending(conn, run_id)
                and not self._list_open_decisions_in_conn(conn, run_id)
                # Only the exact manual resume can restart the engine to
                # re-open a legacy task that has no decision row.
                and (not manual_resume or event_id is not None and latest["kind"] == "run_resumed")
                and (manual_resume or not self._has_waiting_tasks(conn, run_id))
            ):
                if deferred and (event_id is None or not self._deferred_approval(conn, run_id, latest)):
                    return result
                try:
                    # The detached process acquires its own executor lock after this transaction.
                    pid = spawn()
                except Exception as exc:
                    launch_error = exc
                    message = self._record_daemon_spawn_failure(conn, run_id, RunStatus.PAUSED, exc)
                    result = ResolveDaemonResult(None, RunStatus.PAUSED.value, message)
                else:
                    self._log_event_in_conn(conn, run_id, "daemon_spawned", message=f"Detached daemon started (pid={pid})")
                    result = ResolveDaemonResult(pid, RunStatus.RUNNING.value)

            if cached is not None:
                cached["daemon_launch"] = result
                conn.execute("UPDATE run_resolve_idempotency SET response_json = ? WHERE run_id = ? AND idempotency_key = ?",
                             (json.dumps(cached, ensure_ascii=False), run_id, idempotency_key))
        if manual_resume and result.pid is None:
            if launch_error is not None:
                raise launch_error  # Commit the failure receipt before propagating the original error.
            raise ActiveRunError(f"Run {run_id} changed before resumption")
        return result

    @staticmethod
    def _deferred_approval(conn: sqlite3.Connection, run_id: str, latest: sqlite3.Row | None) -> bool:
        """An explicit CLI --resume can follow a recorded approval without repeating it."""
        if not latest or latest["kind"] != "human_decision":
            return False
        answer = json.loads(latest["payload_json"])
        if answer.get("decision") != "approve":
            return False
        for kind, payload in conn.execute("SELECT kind,payload_json FROM events WHERE run_id=? AND id>?",
                                          (run_id, latest["id"])):
            if kind in ("limit_warning", "role_completed", "milestone_fix_round_voided"):
                continue
            if (kind not in ("milestone_signoff_recorded", "review_separation_resolved", "failure_retried")
                    or kind != "milestone_signoff_recorded" and not answer.get("decision_id")
                    or json.loads(payload).get("decision_id") != answer.get("decision_id")):
                return False
        return True

    def _check_separation_choice(
        self, conn: sqlite3.Connection, waiting: RunDecision, decision: str | None, source: str,
    ) -> tuple[list[str], list[str]] | None:
        if waiting["decision_kind"] != "general" or self._opening_reason(conn, waiting) != rs.ERROR_UNSATISFIABLE:
            return None
        options, blocked = rs.decision_choices(
            self, waiting, self._waiting_payloads_in_conn(conn, waiting["run_id"])[waiting["decision_id"]])
        if source != "human" or decision not in options:
            raise ValueError(f"No model meets the review separation rule. A person has to choose: {', '.join(options)}")
        return options, blocked

    def _consume_decision_in_conn(
        self, conn: sqlite3.Connection, waiting: RunDecision, decision: str, note: str, *,
        source: DecisionSource | Literal["policy"], now: float, policy_event_id: int | None = None,
        repair_paths_digest: str | None = None, separation_action: str | None = None,
    ) -> dict[str, Any]:
        run_id, task_id, milestone_id = waiting["run_id"], waiting["task_id"], waiting["milestone_id"]
        self._check_separation_choice(conn, waiting, separation_action, source)
        if source != "human" and self._requires_rfc_confirmation(conn, waiting):
            raise ValueError("Only a human may approve an RFC change or an uncertain amendment")
        next_status = TaskStatus.PENDING
        reconsider = None
        binding = None
        waiver = None
        confirmed: dict[str, Any] | None = None
        if repair_paths_digest is not None and not self._paths_binding_in_conn(conn, waiting):
            raise ValueError("repair_paths_digest only confirms an exact path request")
        if (task_id or milestone_id) and waiting["candidate_sha"]:
            node = NodeKey(run_id, "task" if task_id else "milestone", task_id or milestone_id)
            current = self._repair_state(conn, node)
            if (current and decision == "approve" and waiting["decision_kind"] in (
                    "task_scope_amendment", "milestone_amendment", "merge_conflict")
                    and (not current.approval or current.approval.decision_id != waiting["decision_id"])):
                raise ValueError("Stale decision does not own this candidate")
            if current and current.approval and current.approval.decision_id == waiting["decision_id"]:
                binding = current.approval
                policy = self._latest_approval_policy_in_conn(conn, run_id)
                if decision == "approve" and (
                    self._cycle_superseded(conn, current.candidate)
                    or binding.revision != current.revision or binding.candidate != current.candidate
                    or binding.decision_kind != waiting["decision_kind"]
                    or binding.candidate.candidate_sha != waiting["candidate_sha"]
                    or binding.policy_version != (policy.policy.version if policy else 0)
                ):
                    raise ValueError("Stale or unconfirmed repair decision")
                if decision == "approve" and binding.purpose == ApprovalPurpose.PATHS:
                    # The digest must match the stored request for this candidate and its repair step.
                    if (source != "human" or repair_paths_digest != binding.repair_paths_digest
                            or not repair_trigger(current)):
                        raise ValueError("Exact path approval needs the confirmed repair_paths_digest")
                    confirmed = self._paths_request_in_conn(conn, run_id, waiting["decision_id"], binding)
                    if confirmed is None:
                        raise ValueError("Stored repair path request does not match this decision")
            scope_review = (task_id and current and current.pending and current.pending.kind == "amendment"
                            and binding and binding.purpose == ApprovalPurpose.SCOPE and decision == "approve")
            review_wait = (waiting["decision_kind"] == "general" and current and current.pending
                           and current.pending.kind == "review_wait")
            if review_wait:
                if (not binding or binding.purpose != ApprovalPurpose.REVIEW_RETRY
                        or current.pending.decision_id != waiting["decision_id"] or source != "human"
                        or decision not in ("approve", "reject")
                        or current.candidate.candidate_sha != waiting["candidate_sha"]):
                    raise ValueError("Only a human can approve re-review of this candidate or pause")
            if separation_action == "redo" and current:
                if current.candidate.candidate_sha != waiting["candidate_sha"] or current.merge_intent:
                    raise ValueError("Cannot redo a changed or merging candidate")
                if review_wait:
                    current = replace(current, pending=None, approval=None, correction_error="",
                                      revision=current.revision + 1)
                    conn.execute("UPDATE review_repair_state SET revision=?, state_json=? "
                                 "WHERE run_id=? AND node_kind=? AND target_id=?",
                                 (current.revision, json.dumps(asdict(current)), run_id, node.node_kind, node.target_id))
            elif (review_wait or scope_review) and separation_action != "abort":
                if decision == "approve":
                    next_status = TaskStatus.REVIEWING
                    kind = current.pending.request.review_kind
                    if scope_review:
                        # The same candidate is checked against the approved scope. A scope
                        # decision authorizes neither a new worker nor additional paths.
                        kind = "scene_core_review" if current.duty.scene_slot and not current.duty.original_role else "task"
                    request = replace(current.pending.request, review_id=uuid.uuid4().hex, correction=0, review_kind=kind)
                    if separation_action == "waive_once" and review_wait:
                        purpose = ("milestone_review" if not task_id else "task_scope_review"
                                   if kind in ("scope", "scope_review", "task_scope_review") else "task_review")
                        waiver = self._waiver_binding(current, purpose)
                        conn.execute("INSERT INTO review_waivers VALUES (?, ?, ?, ?)",
                                     (run_id, request.review_id, waiting["decision_id"], json.dumps(waiver)))
                    resumed = replace(current, pending=Pending("review", request), correction_error="",
                                      approval=replace(binding, revision=current.revision + 1) if scope_review else binding,
                                      revision=current.revision + 1)
                    conn.execute("UPDATE review_repair_state SET revision=?, state_json=? "
                                 "WHERE run_id=? AND node_kind=? AND target_id=?",
                                 (resumed.revision, json.dumps(asdict(resumed)), run_id, node.node_kind, node.target_id))
                    self._log_event_in_conn(conn, run_id, "review_requested", task_id=task_id,
                                            milestone_id=milestone_id, payload=dict(review_id=request.review_id,
                                            candidate_id=current.candidate.candidate_id, review_kind=request.review_kind,
                                            decision_id=waiting["decision_id"]))
                else:
                    reconsider = current
        status = "auto_approved" if source == "policy" else "consumed"
        conn.execute(
            "UPDATE run_decisions SET status = ?, consumed_at = ? WHERE decision_id = ?",
            (status, now, waiting["decision_id"]),
        )
        payload = self._waiting_decision_payload(waiting)
        if binding:
            payload.update(purpose=binding.purpose, candidate_id=binding.candidate.candidate_id,
                           cycle=binding.candidate.cycle)
        if confirmed is not None:
            payload.update(repair_paths_digest=binding.repair_paths_digest, repair_grants=[
                dict(issue_id=p["issue_id"], operation=p["operation"], path=p["path"]) for p in confirmed["missing"]])
        payload.update(decision=decision, note=note, at=now, source=source, status=status, consumed_at=now)
        if separation_action == "waive_once":
            if not waiver:
                raise ValueError("A waiver requires a pending review of this candidate")
            payload.update(waiver, separation_action=separation_action, review_id=request.review_id)
        if policy_event_id is not None:
            payload["policy_event_id"] = policy_event_id
        actor = "human" if source == "human" else "engine"
        self._log_event_in_conn(
            conn, run_id, "auto_approved" if source == "policy" else "human_decision", actor=actor,
            task_id=task_id, milestone_id=milestone_id, message=f"Resolved with '{decision}': {note}", payload=payload,
        )
        if reconsider is not None:
            # A refusal pauses the run. Only a fresh decision for this exact
            # candidate can subsequently start a new review request.
            self._open_decision_in_conn(
                conn, run_id, "general", milestone_id, task_id, reconsider.candidate.candidate_sha,
                prompt="评审已暂停。批准后只重新评审原候选，拒绝将保持暂停。", reason="review_only",
            )

        if decision != "approve":
            return payload
        if source == "human":
            self._allow_exhausted_providers(conn)

        reason = waiting["decision_kind"] == "general" and self._opening_reason(conn, waiting)
        if reason == "unfinished_write" and not task_id and (lost := conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND milestone_id=? AND kind='milestone_fix_round' AND id > "
                "(SELECT MAX(id) FROM events WHERE run_id=? AND kind IN ('run_created','failure_retried','milestone_fix_applied'))"
                " ORDER BY id DESC LIMIT 1", (run_id, milestone_id, run_id)).fetchone()):
            # The repair starts over, so the call that ran out of quota does not use up one of the two rounds.
            self._log_event_in_conn(conn, run_id, "milestone_fix_round_voided", milestone_id=milestone_id,
                                    payload=json.loads(lost[0]))
        if (separation_action == "redo" or reason == "unfinished_write") and (task_id or milestone_id) or (
                reason == "budget_exhausted" and read_snapshot(conn, run_id)):
            if task_id:
                conn.execute("UPDATE tasks SET self_heal_count=0, review_reject_count=0, escalated=0, "
                             "current_role=assignee_role WHERE run_id=? AND id=?", (run_id, task_id))
            redo = separation_action == "redo"
            self._log_event_in_conn(
                conn, run_id, "failure_retried", actor="human",
                message="职责分离无解后人工选择重做" if redo else
                f"Retry after {'quota' if reason == 'unfinished_write' else 'repair budget'} approval",
                payload={"source": "human", "decision_id": waiting["decision_id"],
                         **({"separation_redo": True} if redo else {}),
                         "task_ids": [task_id] if task_id else [], "milestone_ids": [] if task_id else [milestone_id]},
            )

        if task_id is not None:
            conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE run_id = ? AND id = ? AND status = ? "
                "AND NOT EXISTS (SELECT 1 FROM run_decisions WHERE run_id = tasks.run_id AND task_id = tasks.id "
                "AND status = 'open')",
                (next_status.value, now, run_id, task_id, TaskStatus.WAITING_HUMAN.value),
            )
        elif waiting["decision_kind"] == "milestone_signoff":
            self._log_event_in_conn(
                conn, run_id, "milestone_signoff_recorded", actor=actor, milestone_id=milestone_id,
                message=f"Signed off milestone {milestone_id}", payload=self._waiting_decision_payload(waiting),
            )
        elif milestone_id is not None:
            conn.execute(
                "UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND id = ? AND status = ? "
                "AND NOT EXISTS (SELECT 1 FROM run_decisions WHERE run_id = milestones.run_id "
                "AND milestone_id = milestones.id AND task_id IS NULL AND status = 'open')",
                (next_status.value, now, run_id, milestone_id, TaskStatus.WAITING_HUMAN.value),
            )
        return payload

    def append_policy_baseline(
        self, run_id: str, gates: list[str] | tuple[str, ...], expected_policy_version: int | None,
        idempotency_key: str | None, *, include_decisions: bool = False,
    ) -> dict[str, object]:
        """Append a baseline and optionally return its snapshot of decisions and new exemptions."""
        _validate_policy_version(expected_policy_version)
        with self._write_transaction() as conn:
            current = self._require_decision_run(conn, run_id)
            replay = self._read_idempotent_response(conn, run_id, idempotency_key, "gates")
            if replay is None:
                normalized = normalize_gates(list(gates) if isinstance(gates, tuple) else gates)
                snapshot = self._latest_approval_policy_in_conn(conn, run_id)
                version = snapshot.policy.version if snapshot else 0
                decisions = self._list_open_decisions_in_conn(conn, run_id)
                if expected_policy_version is not None and expected_policy_version != version:
                    state = self._decision_state(current, snapshot, decisions)
                    raise DecisionConflictError("Approval policy version has changed", state)
                if current["status"] in _TERMINAL_RUN_STATUSES:
                    raise RunTerminalError(run_id, current["status"])
                policy = ApprovalPolicy(normalized, derive_preset(normalized), version + 1, "run_baseline", "explicit")
                if self._repair_contract(conn, run_id) == Contract.V1:
                    for pending in decisions:
                        self._refresh_policy_binding(conn, pending, version)
                self._log_approval_policy_in_conn(conn, run_id, policy)
                previous_gates = snapshot.policy.gates if snapshot else ALLOWED_APPROVAL_GATES
                removed_gates = set(previous_gates).difference(normalized)
                replay = {
                    **policy.to_dict(), "open_decisions": decisions,
                    "newly_exempt_decision_ids": [row["decision_id"] for row in decisions if row["decision_kind"] in removed_gates
                                                  and not self._paths_binding_in_conn(conn, row)
                                                  and not self._requires_rfc_confirmation(conn, row)],
                }
                self._save_idempotent_response(conn, run_id, idempotency_key, replay)
            if include_decisions:
                if "open_decisions" not in replay:
                    # Older receipts contain the policy alone and have no historical decision snapshot.
                    return {**replay, "open_decisions": self._list_open_decisions_in_conn(conn, run_id),
                            "newly_exempt_decision_ids": []}
                return replay
            return {key: replay[key] for key in ("gates", "preset", "version", "scope", "source")}

    def record_human_decision(
        self, run_id: str, decision: str, note: str = "", task_id: str | None = None, *, preserve_pause: bool = False,
        require_single: bool = False, observed_event_id: int | None = None, idempotency_key: str | None = None,
        expected_policy_version: int | None = None,
    ) -> ResolveDecisionResult:
        """Resolve through the legacy run or task selector.

        Studio, the CLI and MCP pass `require_single`: an answer settles one decision and must not approve the others
        unseen, not even others of the same task. Sending a finished run back with `revise` settles them all.
        """
        if decision not in ("approve", "reject", "revise"):
            raise ValueError(f"Unknown human decision: {decision!r}")
        _validate_policy_version(expected_policy_version)
        now = time.time()
        payload = json.dumps({"decision": decision, "note": note, "at": now, "task_id": task_id}, ensure_ascii=False)
        next_status = RunStatus.RUNNING if decision == "approve" else RunStatus.PAUSED
        with self._write_transaction() as conn:
            if idempotency_key is not None:
                replay = self._replay_resolution(conn, run_id, idempotency_key)
                if replay is not None:
                    return replay
            self._reap_stale_locks_in_conn(conn)
            current = self._require_decision_run(conn, run_id)
            if current["status"] in _TERMINAL_RUN_STATUSES:
                raise RunTerminalError(run_id, current["status"])
            if conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} is stopping for replan")
            if conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} still has an executor")
            if next_status == RunStatus.RUNNING:
                conflict = self._conflicting_run(conn, current)
                if conflict:
                    raise ActiveRunError(f"Repository already has active run {conflict}")
            if decision != "revise" and current["status"] == RunStatus.READY_FOR_FINAL_GATE.value:
                raise ValueError(f"Run {run_id} is {current['status']}; use finalize instead of resolve")
            open_decisions = self._list_open_decisions_in_conn(conn, run_id)
            self._check_implicit_answer(conn, current, task_id, observed_event_id, open_decisions)
            if expected_policy_version is not None:
                self._decision_state(current, self._latest_approval_policy_in_conn(conn, run_id),
                                     open_decisions, expected_policy_version)
            signoff = self._pending_milestone_signoff(conn, run_id)
            if task_id is not None and (
                signoff is not None or any(item["decision_kind"] == "milestone_signoff" for item in open_decisions)
            ):
                raise ValueError("Milestone signoff requires a run-level decision")
            selected = [item for item in open_decisions if task_id is None or item["task_id"] == task_id]
            if require_single and decision == "approve" and not selected and not signoff:
                waiting = conn.execute(
                    "SELECT milestone_id,id FROM tasks WHERE run_id=? AND status=? AND (? IS NULL OR id=?)",
                    (run_id, TaskStatus.WAITING_HUMAN, task_id, task_id)).fetchall()
                # A declined request needs its original candidate and a new decision on resume.
                if any(self._declined_wait(conn, run_id, row["milestone_id"], row["id"]) for row in waiting):
                    raise DecisionConflictError(
                        "The previous decision was declined. Resume the run to reopen it.",
                        self._decision_state(current, self._latest_approval_policy_in_conn(conn, run_id), open_decisions))
                if not waiting and (task_id is not None or current["status"] != RunStatus.WAITING_HUMAN):
                    # A run-level approval cannot settle a phase limit or create a new answer.
                    if (task_id is None and current["status"] == RunStatus.PAUSED
                            and self._phase_state(conn, run_id).get("limit_pause")):
                        return dict(run_status=current["status"], remaining_open_decisions=0, should_start_daemon=False)
                    raise DecisionConflictError(
                        f"Run {run_id} has no matching pending approval",
                        self._decision_state(current, self._latest_approval_policy_in_conn(conn, run_id), open_decisions))
            if require_single and len(selected) > 1:
                asked = self._waiting_payloads_in_conn(conn, run_id)
                listed = "; ".join(
                    f"{item['decision_id']} ({item['task_id'] or item['milestone_id'] or 'run'}, {item['decision_kind']}) "
                    + " ".join((asked.get(item["decision_id"], {}).get("prompt") or "").split())[:160]
                    for item in selected)
                raise DecisionConflictError(
                    f"Run {run_id} has {len(selected)} open decisions. Answer one at a time by decision_id: {listed}",
                    self._decision_state(current, self._latest_approval_policy_in_conn(conn, run_id), open_decisions))
            for item in selected:
                self._consume_decision_in_conn(conn, item, decision, note, source="human", now=now)
            remaining = len(open_decisions) - len(selected)
            if decision == "approve" and (not selected or not require_single):
                # An explicit decision only releases its own task. Older runs can
                # also have tasks waiting without any decision record.
                conn.execute(
                    "UPDATE tasks SET status = ?, updated_at = ? WHERE run_id = ? AND status = ? "
                    "AND (? IS NULL OR id = ?) AND NOT EXISTS (SELECT 1 FROM run_decisions "
                    "WHERE run_id = tasks.run_id AND task_id = tasks.id AND status = 'open')",
                    (TaskStatus.PENDING.value, now, run_id, TaskStatus.WAITING_HUMAN.value, task_id, task_id),
                )
            if decision == "approve":
                if current["status"] == RunStatus.PAUSED.value and (
                    preserve_pause or self._phase_state(conn, run_id).get("limit_pause")
                ):
                    next_status = RunStatus.PAUSED
                elif remaining or self._has_waiting_tasks(conn, run_id):
                    next_status = RunStatus.WAITING_HUMAN
            conn.execute(
                "UPDATE runs SET human_decision = ?, status = ?, updated_at = ? WHERE id = ?",
                (payload, next_status.value, now, run_id),
            )
            if not selected:
                self._log_event_in_conn(
                    conn, run_id, "human_decision", actor="human", task_id=task_id,
                    message=f"Human resolved with '{decision}': {note}", payload={"decision": decision, "note": note},
                )
            if signoff is not None and decision == "approve" and not any(
                item["decision_kind"] == "milestone_signoff" for item in selected
            ):
                milestone_id = signoff["milestone_id"]
                self._log_event_in_conn(
                    conn, run_id, "milestone_signoff_recorded", actor="human", milestone_id=milestone_id,
                    message=f"Human signed off milestone {milestone_id}", payload=json.loads(signoff["payload_json"]),
                )
            result = ResolveDecisionResult(
                run_status=next_status.value, remaining_open_decisions=remaining,
                should_start_daemon=next_status == RunStatus.RUNNING and current["status"] == RunStatus.WAITING_HUMAN.value,
            )
            if require_single and result["should_start_daemon"]:
                # A legacy command has no decision ID. Bind its launch to the
                # answer just written, before another client can take over.
                result["launch_event_id"] = self._launch_event(conn, run_id)["id"]
            self._save_idempotent_response(conn, run_id, idempotency_key, result)
            return result

    @staticmethod
    def _pending_milestone_signoff(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        checkpoint = StateStore._query_events_by_kinds(
            conn, run_id, ("milestone_passed", "waiting_human_decision", "milestone_signoff_recorded"),
            columns="kind, milestone_id, payload_json", extra_where="task_id IS NULL",
            order="DESC", limit=1,
        ).fetchone()
        if checkpoint is None or checkpoint["kind"] != "waiting_human_decision":
            return None
        payload = json.loads(checkpoint["payload_json"])
        if payload.get("decision_kind") != "milestone_signoff":
            return None
        # A refusal consumes the card without recording a signature. An unrelated
        # approval must never sign it later. Keep unmatched legacy waits intact.
        key = payload.get("decision_id")
        if isinstance(key, str) and conn.execute(
            "SELECT 1 FROM run_decisions WHERE run_id=? AND milestone_id=? AND decision_id=? "
            "AND decision_kind='milestone_signoff' AND task_id IS NULL "
            "AND status='consumed' AND consumed_at IS NOT NULL",
            (run_id, checkpoint["milestone_id"], key),
        ).fetchone():
            return None
        return checkpoint

    # ------------------------------------------------------------------
    # Plan / Milestones / Tasks
    # ------------------------------------------------------------------

    def register_plan(self, run_id: str, plan: PlanDAG) -> None:
        now = time.time()
        with self._connect() as conn:
            for idx, m in enumerate(plan.milestones):
                branch = f"milestone/{run_id[-6:]}-{m.id.lower()}"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO milestones (
                        run_id, id, idx, title, reviewer_role, gate_commands_json,
                        branch_name, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        m.id,
                        idx,
                        m.title,
                        m.reviewer_role,
                        json.dumps(m.gate_commands, ensure_ascii=False),
                        branch,
                        TaskStatus.PENDING.value,
                        now,
                        now,
                    ),
                )
                for task in m.tasks:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO tasks (
                            run_id, milestone_id, id, title, tier,
                            assignee_role, current_role, reviewer_role,
                            spec_json, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            m.id,
                            task.id,
                            task.title,
                            task.tier.value,
                            task.assignee_role,
                            task.assignee_role,
                            task.reviewer_role,
                            json.dumps(task.to_dict(), ensure_ascii=False),
                            TaskStatus.PENDING.value,
                            now,
                            now,
                        ),
                    )
        self.log_event(
            run_id,
            "plan_registered",
            message=f"Registered {len(plan.milestones)} milestone(s) and "
            f"{sum(len(m.tasks) for m in plan.milestones)} task(s)",
        )

    def get_milestones(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM milestones WHERE run_id = ? ORDER BY idx ASC", (run_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _run_progress_counts_in_conn(
        conn: sqlite3.Connection, run_ids: Sequence[str],
    ) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = {
            str(rid): {
                "milestones_total": 0,
                "milestones_passed": 0,
                "tasks_total": 0,
                "tasks_passed": 0,
            }
            for rid in run_ids
        }
        if not counts:
            return counts
        unique_ids = tuple(counts.keys())
        placeholders = ",".join("?" for _ in unique_ids)
        for row in conn.execute(
            f"SELECT run_id, COUNT(*) AS total, "
            f"SUM(CASE WHEN status = 'PASSED' THEN 1 ELSE 0 END) AS passed "
            f"FROM milestones WHERE run_id IN ({placeholders}) GROUP BY run_id",
            unique_ids,
        ).fetchall():
            entry = counts[str(row["run_id"])]
            entry["milestones_total"] = int(row["total"] or 0)
            entry["milestones_passed"] = int(row["passed"] or 0)
        for row in conn.execute(
            f"SELECT run_id, COUNT(*) AS total, "
            f"SUM(CASE WHEN status = 'PASSED' THEN 1 ELSE 0 END) AS passed "
            f"FROM tasks WHERE run_id IN ({placeholders}) GROUP BY run_id",
            unique_ids,
        ).fetchall():
            entry = counts[str(row["run_id"])]
            entry["tasks_total"] = int(row["total"] or 0)
            entry["tasks_passed"] = int(row["passed"] or 0)
        return counts

    def get_run_progress_counts(self, run_ids: Sequence[str]) -> dict[str, dict[str, int]]:
        unique_ids = tuple(dict.fromkeys(str(rid) for rid in run_ids))
        if not unique_ids:
            return {}
        with self._connect() as conn:
            if self.workspace is not None:
                placeholders = ",".join("?" for _ in unique_ids)
                allowed = {
                    str(r["id"])
                    for r in conn.execute(
                        f"SELECT id FROM runs WHERE id IN ({placeholders}) AND repo_path = ?",
                        (*unique_ids, self.workspace),
                    ).fetchall()
                }
                unique_ids = tuple(rid for rid in unique_ids if rid in allowed)
                if not unique_ids:
                    return {}
            return self._run_progress_counts_in_conn(conn, unique_ids)

    def update_milestone(
        self,
        run_id: str,
        milestone_id: str,
        status: TaskStatus,
        review_json: dict[str, Any] | None = None,
    ) -> None:
        now = time.time()
        with self._connect() as conn:
            if status == TaskStatus.PASSED and self._repair_contract(conn, run_id) == Contract.V1:
                raise SchemaValidationError("v1 milestone completion requires complete_milestone()")
            if review_json is not None:
                conn.execute(
                    "UPDATE milestones SET status = ?, review_json = ?, updated_at = ? "
                    "WHERE run_id = ? AND id = ?",
                    (status.value, json.dumps(review_json, ensure_ascii=False), now, run_id, milestone_id),
                )
            else:
                conn.execute(
                    "UPDATE milestones SET status = ?, updated_at = ? WHERE run_id = ? AND id = ?",
                    (status.value, now, run_id, milestone_id),
                )

    def wait_for_milestone_amendment(
        self, run_id: str, milestone_id: str, prompt: str, *, review: dict[str, Any] | None, reviewer: str,
        candidate_sha: str | None = None,
    ) -> bool:
        """Record the amendment and both waiting states before notifying the owner."""
        with self._write_transaction() as conn:
            if not self._can_wait_for_milestone(conn, run_id):
                return False
            self._open_decision_in_conn(conn, run_id, "milestone_amendment", milestone_id, None, candidate_sha, prompt=prompt)
            if review is not None:
                conn.execute(
                    "UPDATE milestones SET review_json = ? WHERE run_id = ? AND id = ?",
                    (json.dumps(review, ensure_ascii=False), run_id, milestone_id),
                )
            self._log_event_in_conn(
                conn, run_id, "plan_amendment_requested", actor=reviewer, milestone_id=milestone_id,
                message=prompt, payload={"decision_kind": "milestone_amendment"},
            )
            return True

    def milestone_checkpoint(self, run_id: str, milestone_id: str) -> dict[str, Any] | None:
        """Read the latest pass or signoff for a completed milestone."""
        with self._connect() as conn:
            row = self._query_events_by_kinds(
                conn, run_id, ("milestone_passed", "milestone_signoff_recorded"),
                columns="kind, payload_json", extra_where="milestone_id = ?", extra_params=(milestone_id,),
                order="DESC", limit=1,
            ).fetchone()
            return {"kind": row["kind"], "payload_json": row["payload_json"]} if row is not None else None

    def wait_for_milestone_signoff(self, run_id: str, milestone_id: str, prompt: str, *, commit_sha: str) -> bool:
        """Atomically publish the run-level signoff for a passed milestone."""
        with self._write_transaction() as conn:
            if not self._can_wait_for_milestone(conn, run_id):
                return False
            self._open_decision_in_conn(conn, run_id, "milestone_signoff", milestone_id, None, commit_sha, prompt=prompt)
            return True

    @staticmethod
    def _can_wait_for_milestone(conn: sqlite3.Connection, run_id: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM runs WHERE id = ? AND status = ? "
            "AND NOT EXISTS (SELECT 1 FROM run_stop_requests WHERE run_id = runs.id)",
            (run_id, RunStatus.RUNNING.value),
        ).fetchone() is not None

    def wait_for_plan_signoff(self, run_id: str, prompt: str) -> Literal["decided", "cannot_wait", "opened"]:
        """Open the run's single plan signoff, atomically with the checks that it may wait.

        ``decided``: the run already had one, open or settled, and nothing changes. ``cannot_wait``:
        the run is not RUNNING or is stopping, so a pause or stop that just arrived is not passed over.
        """
        with self._write_transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM run_decisions WHERE run_id = ? AND decision_kind = 'plan_signoff'", (run_id,),
            ).fetchone():
                return "decided"
            if not self._can_wait_for_milestone(conn, run_id):
                return "cannot_wait"
            self._open_decision_in_conn(conn, run_id, "plan_signoff", None, None, None, prompt=prompt)
            return "opened"

    def complete_milestone(
        self, run_id: str, milestone_id: str, *, review: dict[str, Any], reviewer: str, message: str,
        deferral_ids: Sequence[str], milestone_commit_sha: str | None,
        verified_state: NodeState | None = None, facts: ProgressFacts | None = None,
    ) -> None:
        """Finish a merged milestone and close its confirmed deferrals atomically."""
        with self._write_transaction() as conn:
            result_sha = None
            open_deferrals = self._open_scope_deferrals_in_conn(conn, run_id, milestone_id)
            if self._repair_contract(conn, run_id) == Contract.V1:
                node = NodeKey(run_id, "milestone", milestone_id)
                if (not verified_state or not facts or review.get("verdict") != "PASS"
                        or self._repair_state(conn, node) != verified_state
                        or not verified_state.merge_intent or verified_state.merge_intent.path != MergePath.DELIVERY
                        or verified_state.candidate.candidate_sha != milestone_commit_sha
                        or any(d["milestone_id"] == milestone_id for d in self._list_open_decisions_in_conn(conn, run_id))):
                    raise SchemaValidationError("Missing verified milestone delivery")
                result_sha = self._verify_merge_result(conn, verified_state, facts, milestone_id)
            if set(open_deferrals) != set(deferral_ids) or (deferral_ids and not milestone_commit_sha):
                raise ValueError(f"Milestone {milestone_id} has unconfirmed scope deferrals")
            if deferral_ids:
                self._log_event_in_conn(
                    conn, run_id, "scope_deferred_resolved", milestone_id=milestone_id,
                    message=f"Verified all deferred requirements for milestone {milestone_id}",
                    payload={"deferral_ids": list(deferral_ids), "milestone_commit_sha": milestone_commit_sha},
                )
            conn.execute(
                "UPDATE milestones SET status = ?, review_json = ?, updated_at = ? WHERE run_id = ? AND id = ?",
                (TaskStatus.PASSED.value, json.dumps(review, ensure_ascii=False), time.time(), run_id, milestone_id),
            )
            self._log_event_in_conn(
                conn, run_id, "milestone_passed", actor=reviewer, milestone_id=milestone_id, message=message,
                payload=({"commit_sha": milestone_commit_sha, "result_sha": result_sha} if result_sha else
                         {"commit_sha": milestone_commit_sha} if milestone_commit_sha else None),
            )

    def get_tasks(self, run_id: str, milestone_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if milestone_id:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE run_id = ? AND milestone_id = ? ORDER BY created_at ASC, id ASC",
                    (run_id, milestone_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at ASC, id ASC",
                    (run_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_task(self, run_id: str, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE run_id = ? AND id = ?", (run_id, task_id)
            ).fetchone()
            return dict(row) if row else None

    def update_task(self, run_id: str, task_id: str, **kwargs: Any) -> None:
        if not kwargs:
            return
        with self._connect() as conn:
            self._update_task_in_conn(conn, run_id, task_id, **kwargs)

    @staticmethod
    def _update_task_in_conn(conn: sqlite3.Connection, run_id: str, task_id: str, **kwargs: Any) -> None:
        now = time.time()
        fields: list[str] = ["updated_at = ?"]
        values: list[Any] = [now]
        for key, value in kwargs.items():
            if isinstance(value, TaskStatus):
                value = value.value
            if key == "last_review_json" and isinstance(value, dict):
                value = json.dumps(value, ensure_ascii=False)
            fields.append(f"{key} = ?")
            values.append(value)
        values.extend([run_id, task_id])
        conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE run_id = ? AND id = ?", values)

    def complete_task(
        self, run_id: str, milestone_id: str, task_id: str, *, actor: str, message: str,
        duration_sec: float, self_heals: int, rejects: int, escalated: bool, summary: str,
        scope_deferral: dict[str, Any] | None = None, commit_sha: str | None = None,
        merge_base_sha: str | None = None, verified_state: NodeState | None = None,
        facts: ProgressFacts | None = None,
    ) -> None:
        """Record a merged task and any scope deferral in the same transaction."""
        payload: dict[str, Any] = {"escalated": escalated, "self_heals": self_heals, "rejects": rejects}
        if commit_sha:
            payload["commit_sha"] = commit_sha
            if merge_base_sha:
                payload["merge_base_sha"] = merge_base_sha
        if summary:
            payload["summary"] = summary
        with self._write_transaction() as conn:
            node = NodeKey(run_id, "task", task_id)
            current = self._repair_state(conn, node)
            if self._repair_contract(conn, run_id) == Contract.V1 or current or verified_state:
                intent = verified_state.merge_intent if verified_state else None
                if (not facts or not intent or verified_state.node != node or intent.path != MergePath.TASK
                        or not commit_sha or merge_base_sha != intent.target_before
                        or current != (verified_state if verified_state.review_required else None)
                        or any(d["task_id"] == task_id for d in self._list_open_decisions_in_conn(conn, run_id))):
                    raise SchemaValidationError("Unverified or stale task completion")
                if not current:
                    prepared = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND task_id=? "
                                            "AND kind='task_merge_prepared' ORDER BY id DESC LIMIT 1",
                                            (run_id, task_id)).fetchone()
                    if not prepared or decode_state(prepared[0]) != verified_state:
                        raise SchemaValidationError("Missing task merge preparation")
                self._verify_merge_result(conn, verified_state, facts, milestone_id, commit_sha)
                payload.update(candidate_id=verified_state.candidate.candidate_id, cycle=verified_state.cycle)
                if scope_deferral is not None:
                    raise SchemaValidationError("V1 deferrals must come from an accepted scope review")
                policy_id = self._scope_policy_event(conn, verified_state, milestone_id)
                if policy_id is not None:
                    review = verified_state.reviews[-1].review
                    scope_deferral = dict(deferral_id=uuid.uuid4().hex, milestone_id=milestone_id,
                                          source_task_id=task_id, commit_sha=commit_sha, policy_event_id=policy_id,
                                          candidate_id=verified_state.candidate.candidate_id,
                                          review_id=review.request.review_id,
                                          items=[item.to_dict() for item in review.deferred_items])
            self._update_task_in_conn(
                conn, run_id, task_id, status=TaskStatus.PASSED, last_error=None, self_heal_count=self_heals,
                review_reject_count=rejects, escalated=int(escalated), duration_sec=duration_sec,
            )
            self._log_event_in_conn(
                conn, run_id, "task_passed", actor=actor, task_id=task_id, milestone_id=milestone_id,
                message=message, payload=payload,
            )
            if scope_deferral is not None:
                self._log_event_in_conn(
                    conn, run_id, "scope_deferred", task_id=task_id, milestone_id=milestone_id,
                    message=f"Deferred cross-path requirements from {task_id} under the project approval policy",
                    payload=scope_deferral,
                )

    def escalate_task(self, run_id: str, task_id: str) -> str:
        """Assign a settled or pending task to its configured escalation role."""
        with self._write_transaction() as conn:
            run = self._require_decision_run(conn, run_id)
            if run["status"] in _TERMINAL_RUN_STATUSES:
                raise RunTerminalError(run_id, run["status"])
            if conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone():
                raise ActiveRunError(f"Run {run_id} is stopping for replan")
            task = conn.execute("SELECT status, spec_json, milestone_id FROM tasks WHERE run_id = ? AND id = ?",
                                (run_id, task_id)).fetchone()
            if task is None:
                raise ValueError(f"Task '{task_id}' not found in run '{run_id}'")
            if task["status"] not in (TaskStatus.PENDING, TaskStatus.WAITING_HUMAN, TaskStatus.FAILED):
                raise ValueError(f"Cannot escalate task {task_id} while it is {task['status']}")
            if self._repair_contract(conn, run_id) == Contract.V1:
                state = self._repair_state(conn, NodeKey(run_id, "task", task_id))
                if self._task_waiting(conn, run_id, task_id) or state and (state.pending or state.merge_intent):
                    raise ValueError("Cannot escalate while a decision, review or merge is pending")
            role = json.loads(task["spec_json"]).get("escalate_role") or "critical_executor"
            now = time.time()
            conn.execute("UPDATE tasks SET current_role = ?, escalated = 1, status = ?, updated_at = ? "
                         "WHERE run_id = ? AND id = ?", (role, TaskStatus.PENDING, now, run_id, task_id))
            conn.execute("INSERT INTO events (run_id, task_id, milestone_id, kind, actor, message, created_at) "
                         "VALUES (?, ?, ?, 'manual_escalation', 'human', ?, ?)",
                         (run_id, task_id, task["milestone_id"], f"Manually escalated to {role}", now))
        return role

    def record_node_models(
        self, run_id: str, node_kind: Literal["task", "milestone"], target_id: str,
        models: dict[str, str | None], *, message: str, review_only: bool = False,
    ) -> Literal["recorded", "not_found", "not_editable"]:
        """Append a node's complete model choice in the transaction that checks the node can still use it.

        A task changes while PENDING or COOLDOWN: dispatch makes it RUNNING in its own transaction before the
        engine reads the events, or wakes immediately from COOLDOWN when reassigned. A milestone
        changes until it settles; its next review or fix reads the choice. Dead executors' locks are left alone.
        """
        with self._write_transaction() as conn:
            run = self._find_run_row(conn, run_id)
            if run is None:
                return "not_found"
            if run["archived_at"] is not None:
                raise RunTerminalError(run_id, "ARCHIVED")
            if run["status"] in (RunStatus.COMPLETED, RunStatus.SUPERSEDED):
                raise RunTerminalError(run_id, run["status"])
            if node_kind == "task":
                row = conn.execute(
                    "SELECT status, milestone_id FROM tasks WHERE run_id = ? AND id = ?", (run_id, target_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT status, id AS milestone_id FROM milestones WHERE run_id = ? AND id = ?", (run_id, target_id),
                ).fetchone()
            if row is None:
                return "not_found"
            if node_kind == "task":
                editable = row["status"] in (TaskStatus.PENDING, TaskStatus.COOLDOWN)
                if not editable and row["status"] == TaskStatus.WAITING_HUMAN and review_only:
                    editable = any(
                        d["task_id"] == target_id and self._opening_reason(conn, d) == rs.ERROR_UNSATISFIABLE
                        for d in self._list_open_decisions_in_conn(conn, run_id)
                    )
                if not editable:
                    return "not_editable"
            elif row["status"] in (TaskStatus.PASSED, TaskStatus.FAILED, TaskStatus.SKIPPED):
                return "not_editable"
            self._log_event_in_conn(
                conn, run_id, "node_model_updated", actor="human", message=message,
                task_id=target_id if node_kind == "task" else None, milestone_id=row["milestone_id"],
                payload={"node_kind": node_kind, "target_id": target_id, **models},
            )
            return "recorded"

    # ------------------------------------------------------------------
    # Provider Subscription Quota Cooldowns
    # ------------------------------------------------------------------

    def get_provider_cooldown(self, provider: str) -> float:
        """Return remaining cooldown seconds (0.0 if ready)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cooldown_until FROM provider_quotas WHERE provider = ?", (provider,)
            ).fetchone()
            if not row:
                return 0.0
            remaining = float(row["cooldown_until"]) - time.time()
            return max(0.0, remaining)

    @staticmethod
    def _get_all_quotas_in_conn(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        now = time.time()
        rows = conn.execute("SELECT * FROM provider_quotas ORDER BY provider ASC").fetchall()
        result = []
        for r in rows:
            item = dict(r)
            item["remaining_sec"] = max(0.0, float(item["cooldown_until"]) - now)
            item.setdefault("reset_at", 0.0)
            item.setdefault("quota_kind", "")
            item.setdefault("rate_limit_summary", "")
            result.append(item)
        return result

    def get_all_quotas(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return self._get_all_quotas_in_conn(conn)

    def get_provider_quota(self, provider: str) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM provider_quotas WHERE provider = ?", (provider,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["remaining_sec"] = max(0.0, float(item["cooldown_until"]) - now)
            item.setdefault("reset_at", 0.0)
            item.setdefault("quota_kind", "")
            item.setdefault("rate_limit_summary", "")
            return item

    def trigger_provider_cooldown(
        self,
        provider: str,
        backoff_schedule: list[int],
        reason: str,
        explicit_wait_sec: float | None = None,
        *,
        reset_at: float | None = None,
        quota_kind: str = "window_cooldown",
        rate_limit_summary: str = "",
        reset_buffer_sec: float = 15.0,
        observed_billing_hits: int | None = None,
    ) -> float:
        """Record a subscription rate-limit event and return applied wait seconds."""
        normalized_kind = quota_kind if quota_kind in ("window_cooldown", "billing_exhausted") else "window_cooldown"
        summary_text = (rate_limit_summary or reason)[:300]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                "SELECT backoff_step, cooldown_hits, cooldown_until, reset_at, quota_kind FROM provider_quotas WHERE provider = ?",
                (provider,),
            ).fetchone()
            step = int(row["backoff_step"]) if row else 0
            hits = int(row["cooldown_hits"]) if row else 0
            if normalized_kind == "billing_exhausted":
                conn.execute(
                    """
                    INSERT INTO provider_quotas (
                        provider, cooldown_until, backoff_step, cooldown_hits,
                        last_reason, updated_at, reset_at, quota_kind, rate_limit_summary
                    )
                    VALUES (?, 0.0, ?, ?, ?, ?, 0.0, 'billing_exhausted', ?)
                    ON CONFLICT(provider) DO UPDATE SET
                        cooldown_until = 0.0,
                        backoff_step = excluded.backoff_step,
                        cooldown_hits = excluded.cooldown_hits,
                        last_reason = excluded.last_reason,
                        updated_at = excluded.updated_at,
                        reset_at = 0.0,
                        quota_kind = 'billing_exhausted',
                        rate_limit_summary = excluded.rate_limit_summary
                    """,
                    (provider, step + 1, hits + 1, reason[:300], now, summary_text),
                )
                return 0.0

            if row and row["quota_kind"] == "billing_exhausted" and hits != observed_billing_hits:
                # A concurrent window limit is another hit, but it cannot put an expiry on a hard stop.
                conn.execute("UPDATE provider_quotas SET cooldown_hits=?, updated_at=? WHERE provider=?",
                             (hits + 1, now, provider))
                return 0.0

            effective_reset_at = (
                float(reset_at)
                if (reset_at is not None and math.isfinite(reset_at) and reset_at > now)
                else 0.0
            )
            if effective_reset_at > 0.0:
                wait_sec = (effective_reset_at - now) + max(0.0, float(reset_buffer_sec))
                if explicit_wait_sec is not None and math.isfinite(explicit_wait_sec) and explicit_wait_sec > 0:
                    wait_sec = max(wait_sec, float(explicit_wait_sec))
            elif explicit_wait_sec is not None and math.isfinite(explicit_wait_sec) and explicit_wait_sec > 0:
                wait_sec = float(explicit_wait_sec)
            else:
                schedule = backoff_schedule or [60, 300, 900]
                wait_sec = float(schedule[min(step, len(schedule) - 1)])
            if row and math.isfinite(row["cooldown_until"]):
                wait_sec = max(wait_sec, float(row["cooldown_until"]) - now)
            if row and math.isfinite(row["reset_at"]) and float(row["reset_at"]) > now:
                effective_reset_at = max(effective_reset_at, float(row["reset_at"]))
            until = now + wait_sec
            conn.execute(
                """
                INSERT INTO provider_quotas (
                    provider, cooldown_until, backoff_step, cooldown_hits,
                    last_reason, updated_at, reset_at, quota_kind, rate_limit_summary
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    backoff_step = excluded.backoff_step,
                    cooldown_hits = excluded.cooldown_hits,
                    last_reason = excluded.last_reason,
                    updated_at = excluded.updated_at,
                    reset_at = excluded.reset_at,
                    quota_kind = excluded.quota_kind,
                    rate_limit_summary = excluded.rate_limit_summary
                """,
                (provider, until, step + 1, hits + 1, reason[:300], now, effective_reset_at, normalized_kind, summary_text),
            )
        return wait_sec

    def reset_provider_backoff(self, provider: str, *, only_if_expired: bool = False,
                               observed_billing_hits: int | None = None) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_quotas (
                    provider, cooldown_until, backoff_step, cooldown_hits,
                    last_reason, updated_at, reset_at, quota_kind, rate_limit_summary
                )
                VALUES (?, 0.0, 0, 0, '', ?, 0.0, '', '')
                ON CONFLICT(provider) DO UPDATE SET
                    cooldown_until = 0.0,
                    backoff_step = 0,
                    updated_at = excluded.updated_at,
                    reset_at = 0.0,
                    quota_kind = '',
                    rate_limit_summary = ''
                WHERE ? = 0 OR (provider_quotas.cooldown_until <= excluded.updated_at
                    AND (provider_quotas.quota_kind != 'billing_exhausted' OR provider_quotas.cooldown_hits = ?))
                """,
                (provider, now, only_if_expired, observed_billing_hits),
            )

    # ------------------------------------------------------------------
    # Telemetry & Audit Events
    # ------------------------------------------------------------------

    def _check_reservation(
        self, conn: sqlite3.Connection, run_id: str, kind: str, payload: dict[str, Any] | None,
        row: sqlite3.Row | None = None,
    ) -> None:
        state = self._phase_state(conn, run_id)
        if not state:
            return
        if kind == "limits_in_force":
            raise ValueError("无人值守运行只使用整期上限")
        row = row or self._require_decision_run(conn, run_id)
        if payload and "failure_epoch" in payload:
            from .diagnosis import DiagnosisError
            retries = conn.execute("SELECT count(*) FROM events WHERE run_id=? AND kind='failure_retried'",
                                   (run_id,)).fetchone()[0]
            if row["status"] != RunStatus.FAILED or retries != payload["failure_epoch"]:
                raise DiagnosisError("diagnosis_stale", "本次失败已失效，未派发诊断")
        if (row["status"] in (RunStatus.PAUSED, RunStatus.SUPERSEDED, RunStatus.COMPLETED)
                or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id=?", (run_id,)).fetchone()
                or state["hits"] or state["limit_pause"]):
            raise RunLimitPause()

    def record_diagnosis_request(
        self, run_id: str, kind: str, *, actor: str, payload: dict[str, Any], message: str = "",
        save_prompt: Callable[[], None] | None = None,
    ) -> tuple[int, str] | None:
        """受理时原子分配诊断序号和 ID，预占前复核归档。已派发调用的结算及结果仍用 log_event。"""
        from .diagnosis import COMPLETED, FAILED, SKIPPED, STARTED, next_diagnosis_id

        if kind not in (STARTED, SKIPPED, "role_invoked"):
            raise ValueError(f"Unexpected diagnosis request: {kind}")
        with self._write_transaction() as conn:
            row = self._require_decision_run(conn, run_id)
            identity = None
            if kind == "role_invoked":
                self._check_reservation(conn, run_id, kind, payload, row)
                if save_prompt is not None:
                    save_prompt()
            elif kind == STARTED or payload["trigger"] != "chat":
                events = [dict(event) for event in self._query_events_by_kinds(
                    conn, run_id, (STARTED, COMPLETED, FAILED, SKIPPED, "failure_retried"),
                    columns="kind, created_at, payload_json",
                )]
                identity = next_diagnosis_id(run_id, row["status"], events, payload["trigger"], payload["failure_epoch"])
                if identity is None:
                    return None
                if kind == STARTED:
                    _, diagnosis_id = identity
                    payload = {**payload, "diagnosis_id": diagnosis_id}
                    message = f"Failure diagnosis {diagnosis_id} started with {payload['target']}"
            self._log_event_in_conn(conn, run_id, kind, actor=actor, message=message, payload=payload)
            return identity if kind == STARTED else None

    def log_event(
        self,
        run_id: str,
        kind: str,
        message: str = "",
        actor: str = "engine",
        task_id: str | None = None,
        milestone_id: str | None = None,
        payload: dict[str, Any] | None = None,
        *, allocation: tuple[dict, dict] | None = None,
    ) -> None:
        if kind == SNAPSHOT_EVENT:
            raise ValueError("unattended_snapshot can only be recorded at launch")
        if kind in ("phase_limits_updated", "phase_usage_inherited"):
            raise ValueError("整期计量事件必须由对应事务写入")
        fields = dict(message=message, actor=actor, task_id=task_id, milestone_id=milestone_id, payload=payload)
        receipt = kind == "role_completed" and payload and payload.get("executor_id")

        def commit() -> None:
            with self._connect() as conn:
                if receipt:
                    conn.execute("INSERT OR IGNORE INTO phase_receipts SELECT ?, ?, ? WHERE NOT EXISTS ("
                                 "SELECT 1 FROM events WHERE run_id=? AND kind='role_completed' "
                                 "AND json_extract(payload_json,'$.call_id')=?)",
                                 (run_id, payload["call_id"], json.dumps(fields), run_id, payload["call_id"]))
                    conn.commit()
                    conn.execute("BEGIN IMMEDIATE")
                    self._publish_receipts(conn)
                    return
                if kind in ("role_invoked", "limits_in_force"):
                    conn.execute("BEGIN IMMEDIATE")
                    self._publish_receipts(conn)
                    self._check_reservation(conn, run_id, kind, payload)
                self._log_event_in_conn(conn, run_id, kind, **fields)
                if allocation:
                    update, event = allocation
                    self._update_task_in_conn(conn, run_id, task_id, **update)
                    self._log_event_in_conn(conn, run_id, "task_allocated", **event)
                if kind in ("role_completed", "panel_member_completed", "panel_synthesized"):
                    self._settle_phase(conn, run_id)

        # Retry only the local transaction. A saved provider result survives a restart.
        deadline = time.monotonic() + 10
        while True:
            try:
                return commit()
            except sqlite3.OperationalError:
                if not (receipt or allocation) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def integrate_milestone_writer(self, run_id: str, mid: str, sha: str) -> None:
        with self._write_transaction() as conn:
            self._integrate_writer(conn, run_id, None, mid, sha)

    @staticmethod
    def _integrate_writer(conn, run_id: str, task_id: str | None, milestone_id: str, sha: str | None) -> None:
        # 按合入事务顺序登记，避免并行任务的派发顺序影响判断。
        row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind=? AND task_id IS ? "
                           "AND milestone_id=? ORDER BY id DESC LIMIT 1",
                           (run_id, rs.WRITER_EVENT, task_id, milestone_id)).fetchone()
        if not row:
            return
        data = json.loads(row[0])
        data.update(integrated=True, candidate_sha=sha or data.get("candidate_sha"))
        if task_id:
            StateStore._log_event_in_conn(conn, run_id, rs.WRITER_EVENT, task_id=task_id, milestone_id=milestone_id,
                                          payload=dict(data, scope="task", target_id=task_id))
        StateStore._log_event_in_conn(conn, run_id, rs.WRITER_EVENT, milestone_id=milestone_id,
                                      payload=dict(data, scope="milestone", target_id=milestone_id))

    @staticmethod
    def _log_event_in_conn(
        conn: sqlite3.Connection, run_id: str, kind: str, *, message: str = "",
        actor: str = "engine", task_id: str | None = None, milestone_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> int:
        if kind in ("task_passed", "milestone_fix_applied") and milestone_id:
            data = payload or {}
            sha, base = data.get("commit_sha"), data.get("merge_base_sha") or data.get("intent", {}).get("target_before")
            if not base or sha != base:  # an empty merge brings in no writer
                StateStore._integrate_writer(conn, run_id, task_id, milestone_id, sha)
        if kind == "role_invoked" and payload and payload.get("call_id") and read_snapshot(conn, run_id):
            # 同一进程释放运行锁后，诊断和追问仍可继续。每笔诊断独立持锁至结算。
            # 调度方用同一份调用身份写入完成回执，审核会逐项核对启动时的字段。
            payload.pop("executor_id", None)
            if payload.get("purpose") in ("diagnosis", "diagnosis_chat"):
                token = _new_lock_token()
                conn.execute("INSERT INTO diagnosis_dispatch_locks (run_id,call_id,token) VALUES (?,?,?)",
                             (run_id, payload["call_id"], token))
            else:
                owner = conn.execute("SELECT token FROM run_execution_locks WHERE run_id=?", (run_id,)).fetchone()
                token = owner[0] if owner and owner[0].startswith(f"pid:{os.getpid()}:") else None
                if token and not _is_lock_token_alive(token):
                    token = None
            if token:
                payload["executor_id"] = hashlib.sha256(token.encode()).hexdigest()
        elif kind == "role_completed" and payload and payload.get("purpose") in ("diagnosis", "diagnosis_chat"):
            conn.execute("DELETE FROM diagnosis_dispatch_locks WHERE run_id=? AND call_id=?",
                         (run_id, payload.get("call_id")))
        now = time.time()
        cursor = conn.execute(
            "INSERT INTO events (run_id, task_id, milestone_id, kind, actor, message, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, task_id, milestone_id, kind, actor, message, json.dumps(payload or {}, ensure_ascii=False), now),
        )
        conn.execute("UPDATE runs SET updated_at = ? WHERE id = ?", (now, run_id))
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def _settle_phase(self, conn: sqlite3.Connection, run_id: str) -> None:
        """回执与停车在同一事务中提交，暂停后仍允许在途调用结算。"""
        state = self._phase_state(conn, run_id)
        if not state:
            return
        for key, value in state["warnings"].items():
            self._log_event_in_conn(
                conn, run_id, "limit_warning", message=f"本期用量已到提醒线（{key}），当前用量 {value}。",
                payload=dict(limit=key, limit_value=state["warning"][key], measured_value=value),
            )
        if not state["settled_hits"]:
            return
        row = self._find_run_row(conn, run_id)
        if not row or row["archived_at"] is not None or row["status"] in (RunStatus.COMPLETED, RunStatus.SUPERSEDED):
            return
        pause = (state["limit_pause"] or {}) if row["status"] == RunStatus.PAUSED else {}
        if not set(state["settled_hits"]).difference(pause.get("hits", ())):
            return
        message = f"整期用量已触顶（{', '.join(state['settled_hits'])}），请调高所有已触顶的上限后手动继续。"
        conn.execute("UPDATE runs SET status='PAUSED',summary=? WHERE id=?", (message, run_id))
        self._log_event_in_conn(
            conn, run_id, "limit_reached", message=message,
            payload=dict(state["reached"], hits=state["settled_hits"], usage=state["usage"], limits=state["limits"],
                         executor_id=self._phase_executor_id(conn, run_id),
                         baseline_event_id=0, previous_status=pause.get("previous_status", row["status"]),
                         previous_summary=pause.get("previous_summary", row["summary"])),
        )

    def _log_approval_policy_in_conn(
        self, conn: sqlite3.Connection, run_id: str, policy: ApprovalPolicy,
    ) -> int:
        return self._log_event_in_conn(
            conn, run_id, "approval_policy_updated",
            actor="human" if policy.source == "explicit" else "engine", payload=policy.to_dict(),
        )

    @staticmethod
    def _latest_approval_policy_in_conn(
        conn: sqlite3.Connection, run_id: str, *, scope: str | None = None,
    ) -> ApprovalPolicySnapshot | None:
        rows = conn.execute(
            "SELECT id, payload_json FROM events WHERE run_id = ? AND kind = 'approval_policy_updated' "
            "ORDER BY id DESC",
            (run_id,),
        )
        latest: ApprovalPolicySnapshot | None = None
        for row in rows:
            payload = json.loads(row["payload_json"])
            if scope is not None and payload.get("scope") != scope:
                continue
            policy = ApprovalPolicy.from_dict(payload)
            if latest is None or policy.version > latest.policy.version:
                latest = ApprovalPolicySnapshot(policy, row["id"])
        return latest

    def effective_approval_policy_snapshot(self, run_id: str) -> ApprovalPolicySnapshot | None:
        """Return the highest-version policy with the event that authorized it."""
        with self._connect() as conn:
            return self._latest_approval_policy_in_conn(conn, run_id)

    def effective_approval_policy(self, run_id: str) -> ApprovalPolicy | None:
        """Return the run's highest-version policy snapshot, if recorded."""
        snapshot = self.effective_approval_policy_snapshot(run_id)
        return snapshot.policy if snapshot is not None else None

    def initialize_approval_policy(self, run_id: str, policy: ApprovalPolicy) -> ApprovalPolicy:
        """Persist a fallback for a legacy run, or return the policy already recorded."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = self._latest_approval_policy_in_conn(conn, run_id)
            if existing is not None:
                return existing.policy
            if conn.execute("SELECT 1 FROM runs WHERE id = ?", (run_id,)).fetchone() is None:
                raise ValueError(f"Run '{run_id}' not found")
            self._log_approval_policy_in_conn(conn, run_id, policy)
            return policy

    def latest_baseline_approval_policy(self, run_id: str) -> ApprovalPolicy | None:
        """Return the highest-version baseline snapshot for lineage inheritance."""
        with self._connect() as conn:
            snapshot = self._latest_approval_policy_in_conn(conn, run_id, scope="run_baseline")
        return snapshot.policy if snapshot is not None else None

    @classmethod
    def _inherited_approval_policy_in_conn(
        cls, conn: sqlite3.Connection, parent_run_id: str,
    ) -> ApprovalPolicy | None:
        baseline = cls._latest_approval_policy_in_conn(conn, parent_run_id, scope="run_baseline")
        return replace(baseline.policy, version=1, source="lineage_inherited") if baseline is not None else None

    def inherited_approval_policy(self, parent_run_id: str) -> ApprovalPolicy | None:
        """Preview the version-one baseline a child would inherit."""
        with self._connect() as conn:
            return self._inherited_approval_policy_in_conn(conn, parent_run_id)

    def next_policy_version(self, run_id: str) -> int:
        """Return the next version based on recorded snapshots, starting at 1."""
        latest = self.effective_approval_policy(run_id)
        return 1 if latest is None else latest.version + 1

    def open_scope_deferrals(self, run_id: str, milestone_id: str) -> list[dict[str, Any]]:
        """Return unresolved deferral payloads for a milestone in event order."""
        with self._connect() as conn:
            return list(self._open_scope_deferrals_in_conn(conn, run_id, milestone_id).values())

    @staticmethod
    def _open_scope_deferrals_in_conn(
        conn: sqlite3.Connection, run_id: str, milestone_id: str,
    ) -> dict[str, dict[str, Any]]:
        rows = StateStore._query_events_by_kinds(
            conn, run_id, ("scope_deferred", "scope_deferred_resolved"),
            columns="kind, milestone_id, payload_json",
            extra_where="milestone_id = ? OR milestone_id IS NULL", extra_params=(milestone_id,),
        )
        pending: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            event_milestone = payload.get("milestone_id", row["milestone_id"])
            if row["kind"] == "scope_deferred":
                deferral_id = payload.get("deferral_id")
                if event_milestone == milestone_id and isinstance(deferral_id, str) and deferral_id:
                    pending[deferral_id] = payload
            elif event_milestone in (None, milestone_id):
                resolved = payload.get("deferral_ids")
                if isinstance(resolved, list):
                    for deferral_id in resolved:
                        if isinstance(deferral_id, str):
                            pending.pop(deferral_id, None)
        return pending

    def get_events(
        self,
        run_id: str,
        task_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM events WHERE run_id = ? AND task_id = ? ORDER BY id DESC LIMIT ?",
                    (run_id, task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM events WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                    (run_id, limit),
                ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def get_events_by_kinds(self, run_id: str, kinds: Sequence[str]) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in self._query_events_by_kinds(conn, run_id, kinds).fetchall()]

    def get_events_after(
        self,
        after_id: int,
        run_ids: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        if run_ids is not None and len(run_ids) == 0:
            return []
        with self._connect() as conn:
            if run_ids is None:
                if self.workspace is None:
                    rows = conn.execute(
                        "SELECT * FROM events WHERE id > ? ORDER BY id ASC",
                        (after_id,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM events WHERE id > ? AND run_id IN "
                        "(SELECT id FROM runs WHERE repo_path = ?) ORDER BY id ASC",
                        (after_id, self.workspace),
                    ).fetchall()
            else:
                unique_ids = tuple(dict.fromkeys(str(rid) for rid in run_ids))
                placeholders = ", ".join("?" for _ in unique_ids)
                if self.workspace is None:
                    rows = conn.execute(
                        f"SELECT * FROM events WHERE id > ? AND run_id IN ({placeholders}) ORDER BY id ASC",
                        (after_id, *unique_ids),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM events WHERE id > ? AND run_id IN "
                        f"(SELECT id FROM runs WHERE id IN ({placeholders}) AND repo_path = ?) ORDER BY id ASC",
                        (after_id, *unique_ids, self.workspace),
                    ).fetchall()
            return [dict(r) for r in rows]
