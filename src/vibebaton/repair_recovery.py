"""Recovery contract: retry cycles, recovery points, candidate refs, handoff and budget views (moved from review_repair)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Iterable, Literal, Mapping

from .schemas import SchemaValidationError


# ---------------------------------------------------------------------------
# Recovery contract (RFC sections 2, 6, 7 and 9). Pure values; the store and
# the engine supply events, Git observations and transactions.
# ---------------------------------------------------------------------------

def _event_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    if payload is None:
        payload = json.loads(event.get("payload_json") or "{}")
    if not isinstance(payload, dict):
        raise SchemaValidationError("Invalid event payload")
    return payload


def milestone_budget(events: Iterable[Mapping[str, Any]], state: NodeState, *,
                     allow_direct_retry: bool = True) -> tuple[int, dict[str, Any]]:
    """Count reservations across cycles, including unfinished writes and scoped heals."""
    attempts: list[tuple[int, str | None]] = []
    evidence = []
    direct_retry = False
    rejected = None
    for event in events:
        if event["kind"] == "failure_retried" and event["id"] == state.cycle:
            retry = _event_payload(event)
            direct_retry = (event.get("actor") == "human" and retry.get("source", "human") == "human"
                            and not retry.get("mode") and not retry.get("decision_id")
                            and state.node.target_id in retry.get("milestone_ids", ()))
        if event.get("milestone_id") != state.node.target_id or event.get("task_id"):
            continue
        if event["kind"] == "repair_attempt_failed":
            failure = _event_payload(event)
            rejected = failure.get("evidence_key") if failure.get("result") == "rejected" else None
        if event["kind"] in ("milestone_gate_failed", "milestone_rejected", "repair_scope_checked",
                             "gate_receipt", "milestone_fix_applied", "milestone_fix_error"):
            evidence.append(event["id"])
        if event["kind"] == "milestone_fix_round":
            data = _event_payload(event)
            if data.get("round") != 0:
                attempts.append((data["round"], data.get("call_id") or str(event["id"])))
        elif event["kind"] == "milestone_fix_round_voided" and attempts:
            number, key = attempts[-1]
            data = _event_payload(event)
            if number == data.get("round") and data.get("call_id", key) == key:
                attempts[-1] = (number, None)
    ids = [key for _, key in attempts if key]
    if len(ids) >= 2:
        # A human can explicitly retry a rejected, unintegrated draft once per
        # request. This never restores an automatic heal or a handoff budget.
        last = state.rounds[-1] if state.rounds else None
        if (allow_direct_retry and direct_retry and rejected and last and last.failure_key == rejected and not last.output_candidate
                and last.input_candidate.cycle < state.cycle and not state.repairs_used and repair_trigger(state)):
            return min(state.repair_limit, 1), {}
        return min(state.repair_limit, state.repairs_used), dict(
            attempt_ids=ids, takeover_reason="milestone_auto_fix_limit",
            candidate_id=state.candidate.candidate_id, evidence_event_ids=evidence)
    return min(state.repair_limit, state.repairs_used + 2 - len(ids)), {}


def _target_ids(payload: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = payload.get(key, [])
    if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
        raise SchemaValidationError(f"Invalid retry targets: {key}")
    if len(set(value)) != len(value):
        raise SchemaValidationError(f"Duplicate retry targets: {key}")
    return tuple(value)


@dataclass(frozen=True)
class RetryScope:
    """Targets of one ``failure_retried`` event.

    ``task_ids`` and ``milestone_ids`` are explicit retries and open a new cycle
    for exactly those nodes. ``reopened_milestone_ids`` are parents reopened only
    so the scheduler can run a selected child; their cycle and used rounds stay.
    A payload without ``reopened_milestone_ids`` is the legacy batch form, in
    which every listed target was retried explicitly.
    """
    event_id: int
    task_ids: tuple[str, ...]
    milestone_ids: tuple[str, ...]
    reopened_milestone_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.event_id) is not int or self.event_id <= 0:
            raise SchemaValidationError("Retry scope needs a persisted event ID")
        if set(self.milestone_ids) & set(self.reopened_milestone_ids):
            raise SchemaValidationError("A milestone is either retried or reopened for scheduling")

    @classmethod
    def from_event(cls, event: Mapping[str, Any]) -> RetryScope:
        if event.get("kind") != "failure_retried":
            raise SchemaValidationError("Not a failure_retried event")
        payload = _event_payload(event)
        return cls(event["id"], _target_ids(payload, "task_ids"), _target_ids(payload, "milestone_ids"),
                   _target_ids(payload, "reopened_milestone_ids"))

    def retries(self, node: NodeKey) -> bool:
        return node.target_id in (self.task_ids if node.node_kind == "task" else self.milestone_ids)

    def reopens(self, node: NodeKey) -> bool:
        return self.retries(node) or (node.node_kind == "milestone" and node.target_id in self.reopened_milestone_ids)


def node_cycle(events: Iterable[Mapping[str, Any]], node: NodeKey) -> int:
    """The ID of the latest ``failure_retried`` that explicitly retries this node, otherwise 0.

    Withdrawn retries are renamed ``failure_retry_interrupted`` and never count.
    Retries of sibling nodes and schedule-only reopenings leave the cycle unchanged.
    """
    cycle = 0
    for event in events:
        if event.get("kind") != "failure_retried":
            continue
        if event.get("run_id", node.run_id) != node.run_id:
            raise SchemaValidationError("Retry event belongs to another run")
        scope = RetryScope.from_event(event)
        if scope.retries(node):
            if scope.event_id <= cycle:
                raise SchemaValidationError("Retry events out of order")
            cycle = scope.event_id
    return cycle


# How the engine settles a call it cut short: a pause cancels it, a dead engine leaves it behind.
CUT_SHORT = ("interrupted", "executor_exited")


def latest_restart(events: Iterable[Mapping[str, Any]], node: NodeKey, cycle: int) -> int:
    """The event after which this task starts over in its own checkout: a retry, or a writer cut short since.

    A process that outlived its engine may still write to the old checkout, so that one is kept as it is.
    A repair left behind by a dead engine is not repeated here. It waits for an explicit retry.
    """
    start = cycle
    for event in events:
        if event["kind"] == "role_completed" and event["id"] > cycle and event["task_id"] == node.target_id:
            data = _event_payload(event)
            if data.get("cycle") == cycle and (
                    data.get("purpose") == "task_execute" and data.get("failure_kind") in CUT_SHORT
                    or data.get("purpose") == "task_repair" and data.get("failure_kind") == "interrupted"):
                start = event["id"]
    return start


@dataclass(frozen=True)
class CycleOpening:
    """Explicit retry of one node. Only this node's per-cycle counters restart."""
    scope: RetryScope
    candidate: Candidate
    repair_limit: int | None = None  # effective limit for the new cycle; None keeps the previous one


def registered_dispatch(state: NodeState) -> RepairRound | None:
    """The charged round registered before dispatch whose output is not sealed yet."""
    last = state.rounds[-1] if state.rounds else None
    return (last if last and last.billing_status == "charged" and last.input_candidate.cycle == state.cycle
            and last.output_candidate is None and not last.failure_key else None)


def open_cycle(state: NodeState, opening: CycleOpening) -> NodeState:
    """Keep issues, history, review duty and earlier candidates. Reset rejects, rounds and grants."""
    scope, candidate = opening.scope, opening.candidate
    limit = state.repair_limit if opening.repair_limit is None else opening.repair_limit
    if not scope.retries(state.node) or scope.event_id <= state.cycle:
        raise SchemaValidationError("Retry does not open a new cycle for this node")
    if candidate.node != state.node or candidate.cycle != scope.event_id:
        raise SchemaValidationError("Candidate belongs to another node or cycle")
    if state.merge_intent:
        raise SchemaValidationError("Reconcile the recorded merge before retrying")
    if registered_dispatch(state):
        raise SchemaValidationError("Registered dispatch has no sealed result or void credential")
    known = {c.candidate_id for c in (state.candidate, *state.superseded_candidates)}
    if candidate.candidate_id in known:
        raise SchemaValidationError("A new cycle needs a newly issued candidate")
    if type(limit) is not int or limit < 0:
        raise SchemaValidationError("Invalid repair limit")
    return replace(
        state, cycle=scope.event_id, candidate=candidate, repair_limit=limit,
        superseded_candidates=(*state.superseded_candidates, state.candidate),
        gate_suite=None, pending=None, approval=None, correction_error="",
        valid_rejects=0, repairs_used=0, revision=state.revision + 1,
    )


class RecoveryPoint(StrEnum):
    NONE = "none"                                # no v1 ledger for this node
    IDLE = "idle"                                # nothing in flight
    REJECT_STORED = "reject_stored"              # valid rejection stored, repair not registered
    DISPATCH_REGISTERED = "dispatch_registered"  # round charged, result not sealed
    CANDIDATE_SEALED = "candidate_sealed"        # repair output sealed, review not queued
    AWAITING_REVIEW = "awaiting_review"          # review or its one correction outstanding
    WAITING_HUMAN = "waiting_human"              # review wait or scope amendment
    MERGE_RECORDED = "merge_recorded"            # merge intent stored; Git may already have merged


def recovery_point(state: NodeState | None) -> RecoveryPoint:
    if state is None:
        return RecoveryPoint.NONE
    if state.merge_intent:
        return RecoveryPoint.MERGE_RECORDED
    if registered_dispatch(state):
        return RecoveryPoint.DISPATCH_REGISTERED
    if state.current_rounds and state.current_rounds[-1].failure_key:
        return RecoveryPoint.IDLE
    pending = state.pending.kind if state.pending else None
    if pending == "review":
        return RecoveryPoint.AWAITING_REVIEW
    if repair_trigger(state):
        return RecoveryPoint.REJECT_STORED
    if pending:
        return RecoveryPoint.WAITING_HUMAN
    last = state.rounds[-1] if state.rounds else None
    if last and last.output_candidate == state.candidate and not state.gate_suite:
        return RecoveryPoint.CANDIDATE_SEALED
    return RecoveryPoint.IDLE


VOID_REASONS = ("not_dispatched", "startup_error", "template_error", "auth_failed", "auth_expired", "gate_environment")


@dataclass(frozen=True)
class VoidCredential:
    """Evidence that a registered dispatch never executed. Refunds at most once per call."""
    node: NodeKey
    cycle: int
    round: int
    call_id: str
    reason: str

    def __post_init__(self) -> None:
        if (type(self.cycle) is not int or self.cycle < 0 or type(self.round) is not int or self.round < 1
                or not self.call_id.strip() or self.reason not in VOID_REASONS):
            raise SchemaValidationError("Invalid void credential")

    @property
    def operation_id(self) -> str:
        return f"void/{self.cycle}/{self.round}/{self.call_id}"

    def applies_to(self, state: NodeState, *, call_id: str | None = None) -> bool:
        active = registered_dispatch(state)
        return bool(active and self.call_id == call_id
                    and (self.node, self.cycle, self.round) == (state.node, state.cycle, active.round))


CANDIDATE_REF_PREFIX = "refs/vibebaton/repair/"


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def candidate_ref(candidate: Candidate) -> str:
    """Local ref that keeps a candidate alive across cleanup, restart and archive.

    Both digests cover the full identity, so runs that share an ID suffix or a
    target ID never share a ref. No model or path text enters the name.
    """
    node = candidate.node
    return (CANDIDATE_REF_PREFIX + _digest(node.run_id, node.node_kind, node.target_id)
            + "/" + _digest(candidate.cycle, candidate.candidate_id, candidate.base_sha,
                            candidate.candidate_sha, candidate.tree_sha, candidate.repair_contract))


def verify_candidate_ref(candidate: Candidate, ref: str, *, commit_sha: str | None, tree_sha: str | None) -> None:
    """Check a ref and its observed commit and tree against the full candidate identity."""
    if ref != candidate_ref(candidate):
        raise SchemaValidationError("Candidate ref belongs to another node or candidate")
    if commit_sha is None:
        raise SchemaValidationError("Candidate ref is missing")
    if (commit_sha, tree_sha) != (candidate.candidate_sha, candidate.tree_sha):
        raise SchemaValidationError("Candidate ref was moved")


class HandoffGroup(StrEnum):
    RERUN = "rerun"          # reimplement from the handed-back commit, then verify
    VERIFY = "verify"        # gates and review on the handed-back commit only
    UNTOUCHED = "untouched"  # keeps its previous state


@dataclass(frozen=True)
class HandoffObligation:
    node: NodeKey
    group: HandoffGroup
    paths: tuple[str, ...] = ()
    issue_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        paths = tuple(_path(p, "paths") for p in self.paths)
        if (not isinstance(self.group, HandoffGroup) or len(set(paths)) != len(paths)
                or len(set(self.issue_ids)) != len(self.issue_ids)
                or (self.group == HandoffGroup.UNTOUCHED and paths)):
            raise SchemaValidationError("Invalid handoff obligation")
        object.__setattr__(self, "paths", tuple(sorted(paths)))


@dataclass(frozen=True)
class HandoffPlan:
    """Frozen inside the handoff transaction. Nothing passes until its verification passes."""
    run_id: str
    milestone_id: str
    baseline_sha: str
    handoff_sha: str
    obligations: tuple[HandoffObligation, ...]

    def __post_init__(self) -> None:
        nodes = [o.node for o in self.obligations]
        if (not all(v.strip() for v in (self.run_id, self.milestone_id, self.baseline_sha, self.handoff_sha))
                or self.baseline_sha == self.handoff_sha or len(set(nodes)) != len(nodes)
                or any(n.run_id != self.run_id or (n.node_kind == "milestone" and n.target_id != self.milestone_id)
                       for n in nodes)):
            raise SchemaValidationError("Invalid handoff plan")

    @property
    def outstanding(self) -> tuple[NodeKey, ...]:
        return tuple(o.node for o in self.obligations if o.group != HandoffGroup.UNTOUCHED)


@dataclass(frozen=True)
class RecoveryRequest:
    """Identity of a retry or handoff request for idempotent replay."""
    run_id: str
    operation: Literal["retry", "handoff"]
    idempotency_key: str
    targets: tuple[str, ...]
    retry_model: str | None = None

    def __post_init__(self) -> None:
        if (self.operation not in ("retry", "handoff") or not self.run_id.strip() or not self.idempotency_key.strip()
                or not self.targets or any(not t.strip() for t in self.targets)
                or len(set(self.targets)) != len(self.targets)):
            raise SchemaValidationError("Invalid recovery request")
        object.__setattr__(self, "targets", tuple(sorted(self.targets)))

    def replays(self, prior: RecoveryRequest) -> bool:
        """True for a replay of ``prior``. Reusing its key for other targets is a conflict."""
        if (prior.run_id, prior.idempotency_key) != (self.run_id, self.idempotency_key):
            return False
        if prior != self:
            raise SchemaValidationError("idempotency_key_conflict")
        return True


@dataclass(frozen=True)
class Usage:
    invocations: int
    model_duration_sec: float
    reported_cost_usd: float
    unreported_cost_invocations: int

    @classmethod
    def from_usage(cls, usage: Mapping[str, Any]) -> Usage:
        return cls(usage["invocations"], usage["model_duration_sec"], usage["reported_cost_usd"],
                   usage["unreported_cost_invocations"])


@dataclass(frozen=True)
class RepairBudget:
    """Three independent readings. None of them can be derived from another."""
    cumulative: Usage                 # since run start, never reset
    period: Usage                     # since the current limits_in_force baseline
    period_baseline_event_id: int
    cycle: int
    valid_rejects: int
    repairs_used: int
    repair_limit: int | None          # None until the node enters review or repair


@dataclass(frozen=True)
class RecoveryView:
    node: NodeKey
    contract: Contract
    cycle: int                        # derived from failure_retried events
    state: NodeState | None
    point: RecoveryPoint
    budget: RepairBudget

    @property
    def cycle_pending(self) -> bool:
        """An explicit retry was recorded but the ledger has not opened that cycle."""
        return self.state is not None and self.state.cycle != self.cycle


# Define the exports before review_repair re-exports them, regardless of import order.
from .review_repair import _path, Candidate, Contract, NodeKey, NodeState, repair_trigger, RepairRound  # noqa: E402
