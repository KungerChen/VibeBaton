"""Versioned, immutable review ledger and its JSON representation."""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Mapping

from .schemas import CriterionBinding, DeferredScopeItem, SchemaValidationError, VerdictKind, _issue_tier, is_reserved_filename

REPAIR_CONTRACT = 1


class Contract(StrEnum):
    LEGACY = "legacy"
    V1 = "v1"
    UNKNOWN = "unknown"
    INCONSISTENT = "inconsistent"


def select_contract(run_created: Mapping[str, object], *, has_state: bool = False) -> Contract:
    """Inspect only this run's creation event. Explicit null/bool are unknown versions."""
    if "repair_contract" not in run_created:
        return Contract.INCONSISTENT if has_state else Contract.LEGACY
    marker = run_created["repair_contract"]
    return Contract.V1 if type(marker) is int and marker == REPAIR_CONTRACT else Contract.UNKNOWN


def require_contract(run_created: Mapping[str, object], *, has_state: bool = False) -> Contract:
    contract = select_contract(run_created, has_state=has_state)
    if contract in (Contract.UNKNOWN, Contract.INCONSISTENT):
        raise SchemaValidationError(f"repair_contract: {contract}")
    return contract


@dataclass(frozen=True)
class NodeKey:
    run_id: str
    node_kind: Literal["task", "milestone"]
    target_id: str

    def __post_init__(self) -> None:
        if self.node_kind not in ("task", "milestone") or not self.run_id.strip() or not self.target_id.strip():
            raise SchemaValidationError("Invalid repair node key")


@dataclass(frozen=True)
class Candidate:
    node: NodeKey
    cycle: int  # failure_retried event ID, initially zero
    candidate_id: str
    base_sha: str
    candidate_sha: str
    tree_sha: str
    repair_contract: int = REPAIR_CONTRACT

    def __post_init__(self) -> None:
        require_contract({"repair_contract": self.repair_contract})
        if type(self.cycle) is not int or self.cycle < 0 or not all(
            value.strip() for value in (self.candidate_id, self.base_sha, self.candidate_sha, self.tree_sha)
        ):
            raise SchemaValidationError("Invalid candidate binding")


@dataclass(frozen=True)
class GateSuite:
    gate_suite_id: str
    candidate: Candidate
    passed: bool
    receipt_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.gate_suite_id.strip() or type(self.passed) is not bool:
            raise SchemaValidationError("Invalid gate suite")
        if len(set(self.receipt_ids)) != len(self.receipt_ids) or any(not r.strip() for r in self.receipt_ids):
            raise SchemaValidationError("Invalid gate receipts")


@dataclass(frozen=True)
class EvidenceRef:
    id: str
    kind: Literal["change", "file", "gate"]
    artifact_key: str


@dataclass(frozen=True)
class ReviewRequest:
    review_id: str
    candidate: Candidate
    review_kind: str
    required_issue_ids: tuple[str, ...]
    evidence: tuple[EvidenceRef, ...]
    # Engine-confirmed (resolved issue, current receipt) pairs after impact/binding checks.
    reused: tuple[tuple[str, str], ...] = ()
    correction: int = 0
    no_commands: bool = False  # confirmed against the registered plan at dispatch

    def __post_init__(self) -> None:
        if (not self.review_id.strip() or not self.review_kind.strip() or self.correction not in (0, 1)
                or type(self.no_commands) is not bool):
            raise SchemaValidationError("Invalid review request")


@dataclass(frozen=True)
class RelatedPath:
    path: str
    reason: str


@dataclass(frozen=True)
class Finding:
    file: str
    category: str
    message: str
    criterion: str = ""
    suggested_fix: str = ""
    verification: str = ""
    line: int | None = None
    symbol: str = ""
    related_paths: tuple[RelatedPath, ...] = ()
    tier: str = "blocking"

    @property
    def identity(self) -> tuple[str, ...]:
        return self.file, self.category, self.criterion, " ".join(self.message.split())


class IssueStatus(StrEnum):
    OPEN = "open"
    PENDING_REVIEW = "pending_review"
    RESOLVED = "resolved"
    REOPENED = "reopened"


@dataclass(frozen=True)
class IssueCheck:
    id: str
    result: Literal["open", "resolved", "reopened"]
    refs: tuple[str, ...]
    evidence: str


@dataclass(frozen=True)
class IssueEvent:
    review_id: str
    candidate_id: str
    reviewer: str
    status: IssueStatus
    disposition: Literal["new_finding", "persistent", "regression", "resolved"]
    evidence: str
    refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Issue:
    id: str
    finding: Finding
    status: IssueStatus
    history: tuple[IssueEvent, ...]
    source_id: str = ""  # Qualified task ID for a milestone regression.

    @property
    def first_review_id(self) -> str:
        return self.history[0].review_id

    @property
    def last_review_id(self) -> str:
        return self.history[-1].review_id


@dataclass(frozen=True)
class RepairAttempt:
    attempt: int
    actual_target: str
    artifact_key: str


@dataclass(frozen=True)
class RepairRound:
    round: int
    trigger_review_id: str | None
    input_candidate: Candidate
    issue_ids: tuple[str, ...]
    allowed_files: tuple[str, ...]
    planned_target: str
    billing_status: Literal["charged", "voided"]
    attempts: tuple[RepairAttempt, ...] = ()
    output_candidate: Candidate | None = None
    changed_paths: tuple[str, ...] = ()
    receipt_key: str | None = None
    void_reason: str | None = None
    failure_key: str | None = None  # a completed but rejected output, still charged


@dataclass(frozen=True)
class ChangeCheck:
    id: str
    result: Literal["related", "unrelated"]
    evidence: str
    issue_ids: tuple[str, ...] = ()
    new_issue_index: int | None = None


@dataclass(frozen=True)
class Review:
    """Normalized result from validate_review. Request and actual reviewer are engine supplied.

    The artifact retains raw output and change checks. Delta and deferral checks must
    be completed upstream before declaring the candidate eligible for PASS.
    """
    request: ReviewRequest
    reviewer: str
    verdict: VerdictKind
    summary: str
    blocking_issues: tuple[Finding, ...] = ()
    issue_checks: tuple[IssueCheck, ...] = ()
    nitpicks: tuple[str, ...] = ()
    escalate_reason: str = ""
    artifact_key: str = ""
    delta_result: Literal["related", "unrelated", "not_applicable"] = "not_applicable"
    deferrals_verified: bool = True
    change_checks: tuple[ChangeCheck, ...] = ()
    resolved_deferral_ids: tuple[str, ...] = ()
    deferred_items: tuple[DeferredScopeItem, ...] = ()
    task_findings: tuple[tuple[str, Finding], ...] = ()
    # Receipt IDs refer to this accepted review's immutable gate suite.
    resolution_proofs: tuple[tuple[str, str, Coverage], ...] = ()
    handoff_checks: tuple[IssueCheck, ...] = ()


@dataclass(frozen=True)
class AcceptedReview:
    review: Review
    effective_verdict: VerdictKind
    downgrade_reason: str = ""
    gate_suite: GateSuite | None = None


@dataclass(frozen=True)
class Pending:
    kind: Literal["review", "repair", "amendment", "review_wait"]
    request: ReviewRequest
    decision_id: str = ""


@dataclass(frozen=True)
class ReviewFailure:
    request: ReviewRequest
    error: str
    artifact_key: str
    unavailable: bool = False
    needs_split: bool = False
    diagnostic: str = ""


class TakeoverReason(StrEnum):
    SECOND_MINOR = "second_minor"
    MAJOR = "major"
    GATE = "gate"
    EXECUTION = "execution"
    PATH = "path"
    MANUAL = "manual"


class ReviewSource(StrEnum):
    PLANNED = "planned"
    SCENE = "scene_core"
    REJECT = "valid_reject"
    UPGRADE = "capability_upgrade"
    TAKEOVER = "takeover"


@dataclass(frozen=True)
class ReviewDuty:
    original_role: str | None = None
    scene_domain: str | None = None
    scene_slot: tuple[str, ...] = ()
    manual_model: str | None = None
    sources: tuple[ReviewSource, ...] = ()
    takeover_reason: TakeoverReason | None = None

    def __post_init__(self) -> None:
        if bool(self.scene_domain) != bool(self.scene_slot):
            raise SchemaValidationError("Incomplete scene review seat")
        sources = list(self.sources)
        if self.takeover_reason:
            sources.append(ReviewSource.TAKEOVER)
        if self.original_role:
            sources.append(ReviewSource.PLANNED)
        if self.scene_domain:
            sources.append(ReviewSource.SCENE)
        object.__setattr__(self, "sources", tuple(dict.fromkeys(map(ReviewSource, sources))))

    def triggered(self, *, takeover: bool = False, upgraded: bool = False, rejected: bool = False) -> ReviewDuty:
        # Only actual transitions count. Initial assignment to an expert is not a takeover.
        added = tuple(source for flag, source in (
            (takeover, ReviewSource.TAKEOVER), (upgraded, ReviewSource.UPGRADE),
            (rejected, ReviewSource.REJECT),
        ) if flag)
        return replace(self, sources=self.sources + added)

    def reviewer(self, configured: Mapping[str, object]) -> str | None:
        if not self.sources:
            return None
        if self.original_role:
            return self.original_role if self.original_role in configured else None
        return next((r for r in ("micro_orchestrator", "milestone_reviewer") if r in configured), None)


class ApprovalPurpose(StrEnum):
    REVIEW_RETRY = "review_retry"
    REVIEW_AUTH = "review_auth"
    SCOPE = "scope_amendment"
    PATHS = "repair_paths"
    CONFLICT = "merge_conflict"
    PLAN = "plan_signoff"
    MILESTONE = "milestone_signoff"
    FINAL = "final_merge"


@dataclass(frozen=True)
class ApprovalBinding:
    decision_id: str
    candidate: Candidate
    decision_kind: str
    purpose: ApprovalPurpose
    policy_version: int
    revision: int  # invalidated by any change of pending work
    repair_paths_digest: str = ""

    def __post_init__(self) -> None:
        task = self.candidate.node.node_kind == "task"
        if self.purpose in (ApprovalPurpose.REVIEW_AUTH, ApprovalPurpose.REVIEW_RETRY):
            kind = "general"
        elif self.purpose in (ApprovalPurpose.SCOPE, ApprovalPurpose.PATHS):
            kind = "task_scope_amendment" if task else "milestone_amendment"
        else:
            kind = self.purpose.value
            if task and self.purpose != ApprovalPurpose.CONFLICT:
                raise SchemaValidationError("Signoff cannot target a task")
        if (not self.decision_id.strip() or self.decision_kind != kind
                or any(type(n) is not int or n < 0 for n in (self.policy_version, self.revision))
                or (self.purpose == ApprovalPurpose.PATHS and not re.fullmatch("[a-f0-9]{64}", self.repair_paths_digest))
                or (self.purpose != ApprovalPurpose.PATHS and self.repair_paths_digest)):
            raise SchemaValidationError("Invalid decision binding")


class MergePath(StrEnum):
    TASK = "task_to_milestone"
    INTERNAL = "milestone_fix"
    DELIVERY = "milestone_to_run"


@dataclass(frozen=True)
class MergeIntent:
    path: MergePath
    candidate: Candidate
    source_ref: str
    source_sha: str
    target_ref: str
    target_before: str
    expected_tree: str

    def __post_init__(self) -> None:
        if (not isinstance(self.path, MergePath) or (self.path == MergePath.TASK) != (self.candidate.node.node_kind == "task")
                or self.source_sha != self.candidate.candidate_sha or self.source_ref == self.target_ref
                or not all(v.strip() for v in (self.source_ref, self.target_ref, self.target_before, self.expected_tree))):
            raise SchemaValidationError("Invalid merge intent")


@dataclass(frozen=True)
class NodeState:
    node: NodeKey
    cycle: int
    repair_limit: int
    candidate: Candidate
    gate_suite: GateSuite | None = None
    pending: Pending | None = None
    issues: tuple[Issue, ...] = ()
    reviews: tuple[AcceptedReview, ...] = ()
    rounds: tuple[RepairRound, ...] = ()
    valid_rejects: int = 0
    repairs_used: int = 0
    revision: int = 0
    repair_contract: int = REPAIR_CONTRACT
    superseded_candidates: tuple[Candidate, ...] = ()
    correction_error: str = ""
    duty: ReviewDuty = ReviewDuty()
    approval: ApprovalBinding | None = None
    merge_intent: MergeIntent | None = None
    review_required: bool = field(init=False)

    def __post_init__(self) -> None:
        require_contract({"repair_contract": self.repair_contract})
        if not self.duty.sources:
            if self.node.node_kind == "milestone":
                object.__setattr__(self, "duty", replace(self.duty, original_role="milestone_reviewer"))
            elif self.pending and self.pending.kind == "review":
                scene = self.pending.request.review_kind in ("scene_core", "scene_core_review")
                source = ReviewSource.SCENE if scene else ReviewSource.PLANNED
                object.__setattr__(self, "duty", replace(self.duty, sources=(source,)))
        if self.valid_rejects and ReviewSource.REJECT not in self.duty.sources:
            object.__setattr__(self, "duty", self.duty.triggered(rejected=True))
        object.__setattr__(self, "review_required", bool(self.duty.sources))
        if any(type(n) is not int or n < 0 for n in (
            self.cycle, self.repair_limit, self.valid_rejects, self.repairs_used, self.revision
        )):
            raise SchemaValidationError("Invalid repair counters")
        if (self.node, self.cycle) != (self.candidate.node, self.candidate.cycle):
            raise SchemaValidationError("Candidate belongs to another node or cycle")
        if self.gate_suite and self.gate_suite.candidate != self.candidate:
            raise SchemaValidationError("Gate suite belongs to another candidate")
        if self.pending and self.pending.request.candidate != self.candidate:
            raise SchemaValidationError("Request belongs to another candidate")
        bindings: dict[tuple[int, str], Candidate] = {}

        def bind(candidate: Candidate) -> None:
            key = (candidate.cycle, candidate.candidate_id)
            if candidate.node != self.node or bindings.setdefault(key, candidate) != candidate:
                raise SchemaValidationError("Candidate identity conflict")

        bind(self.candidate)
        for prior in self.superseded_candidates:
            bind(prior)
        for accepted in self.reviews:
            prior = accepted.review.request.candidate
            bind(prior)
            if accepted.gate_suite and accepted.gate_suite.candidate != prior:
                raise SchemaValidationError("Historical gate suite belongs to another candidate")
        for item in self.rounds:
            bind(item.input_candidate)
            if item.output_candidate:
                bind(item.output_candidate)
        if any(issue.id != f"B{i:03d}" for i, issue in enumerate(self.issues, 1)):
            raise SchemaValidationError("Issue ledger must retain every assigned ID in order")

    @property
    def current_rounds(self) -> tuple[RepairRound, ...]:
        """Only this cycle's work controls dispatch and integration. IDs remain historical."""
        return tuple(r for r in self.rounds if r.input_candidate.cycle == self.cycle)

    @property
    def current_reviews(self) -> tuple[AcceptedReview, ...]:
        return tuple(r for r in self.reviews if r.review.request.candidate.cycle == self.cycle)

    @property
    def unresolved(self) -> tuple[Issue, ...]:
        return tuple(issue for issue in self.issues if issue.status != IssueStatus.RESOLVED)


def decode_state(raw: str) -> NodeState:
    """Rebuild immutable v1 objects from the JSON representation of asdict(state)."""
    def candidate(d: dict[str, Any]) -> Candidate:
        return Candidate(**{**d, "node": NodeKey(**d["node"])})

    def request(d: dict[str, Any]) -> ReviewRequest:
        return ReviewRequest(**{
            **d, "candidate": candidate(d["candidate"]), "required_issue_ids": tuple(d["required_issue_ids"]),
            "evidence": tuple(EvidenceRef(**e) for e in d["evidence"]),
            "reused": tuple(tuple(pair) for pair in d["reused"]),
        })

    def finding(d: dict[str, Any]) -> Finding:
        return Finding(**{**d, "related_paths": tuple(RelatedPath(**p) for p in d["related_paths"])})

    def gate_suite(d: dict[str, Any] | None) -> GateSuite | None:
        if d is None:
            return None
        return GateSuite(d["gate_suite_id"], candidate(d["candidate"]), d["passed"], tuple(d["receipt_ids"]))

    def accepted(d: dict[str, Any]) -> AcceptedReview:
        r = d["review"]
        review = Review(**{
            **r, "request": request(r["request"]), "verdict": VerdictKind(r["verdict"]),
            "blocking_issues": tuple(map(finding, r["blocking_issues"])), "nitpicks": tuple(r["nitpicks"]),
            "issue_checks": tuple(IssueCheck(**{**c, "refs": tuple(c["refs"])}) for c in r["issue_checks"]),
            "change_checks": tuple(ChangeCheck(**{**c, "issue_ids": tuple(c["issue_ids"])})
                                   for c in r.get("change_checks", ())),
            "resolved_deferral_ids": tuple(r.get("resolved_deferral_ids", ())),
            "handoff_checks": tuple(IssueCheck(**{**c, "refs": tuple(c["refs"])})
                                    for c in r.get("handoff_checks", ())),
            "deferred_items": tuple(map(DeferredScopeItem.from_dict, r.get("deferred_items", ()))),
            "task_findings": tuple((key, finding(f)) for key, f in r.get("task_findings", ())),
            "resolution_proofs": tuple(
                (key, receipt, Coverage(CriterionRef(**proof["criterion"]), proof["command"]))
                for key, receipt, proof in r.get("resolution_proofs", ())
            ),
        })
        return AcceptedReview(review, VerdictKind(d["effective_verdict"]), d["downgrade_reason"],
                              gate_suite(d.get("gate_suite")))

    data = json.loads(raw)
    require_contract({"repair_contract": data["repair_contract"]})
    flag = data.pop("review_required", None)
    if duty := data.get("duty"):
        data["duty"] = ReviewDuty(**{
            **duty, "scene_slot": tuple(duty["scene_slot"]),
            "takeover_reason": TakeoverReason(duty["takeover_reason"]) if duty.get("takeover_reason") else None,
        })
    if approval := data.get("approval"):
        data["approval"] = ApprovalBinding(**{
            **approval, "candidate": candidate(approval["candidate"]), "purpose": ApprovalPurpose(approval["purpose"]),
        })
    if intent := data.get("merge_intent"):
        data["merge_intent"] = MergeIntent(**{
            **intent, "candidate": candidate(intent["candidate"]), "path": MergePath(intent["path"]),
        })
    data["node"] = NodeKey(**data["node"])
    data["candidate"] = candidate(data["candidate"])
    data["gate_suite"] = gate_suite(data["gate_suite"])
    data["superseded_candidates"] = tuple(map(candidate, data.get("superseded_candidates", ())))
    if (pending := data["pending"]) is not None:
        data["pending"] = Pending(pending["kind"], request(pending["request"]), pending.get("decision_id", ""))
    data["issues"] = tuple(Issue(
        i["id"], finding(i["finding"]), IssueStatus(i["status"]),
        tuple(IssueEvent(**{**e, "refs": tuple(e["refs"]), "status": IssueStatus(e["status"])})
              for e in i["history"]),
        i.get("source_id", ""),
    ) for i in data["issues"])
    data["reviews"] = tuple(map(accepted, data["reviews"]))
    data["rounds"] = tuple(RepairRound(**{
        **r, "input_candidate": candidate(r["input_candidate"]),
        "output_candidate": candidate(r["output_candidate"]) if r["output_candidate"] else None,
        "attempts": tuple(RepairAttempt(**a) for a in r["attempts"]),
        "issue_ids": tuple(r["issue_ids"]), "allowed_files": tuple(r["allowed_files"]),
        "changed_paths": tuple(r["changed_paths"]),
    }) for r in data["rounds"])
    state = NodeState(**data)
    if flag is not None and state.review_required is not flag:
        raise SchemaValidationError("Inconsistent review obligation")
    return state


@dataclass(frozen=True)
class ReviewDispatch:
    request: ReviewRequest
    gate_suite: GateSuite | None


def passed_repair(state: NodeState, output: Candidate | None) -> bool:
    """A repair that passed its own review may be merged with parallel work, which is then reviewed again."""
    return any(a.effective_verdict == VerdictKind.PASS and a.review.request.candidate == output
               for a in state.current_reviews)


def queue_review(state: NodeState, dispatch: ReviewDispatch) -> NodeState:
    request = dispatch.request
    if any(a.review.request.review_id == request.review_id for a in state.reviews):
        raise SchemaValidationError("Already accepted review_id")
    pending = state.pending
    if pending and pending.kind == "review_wait":
        raise SchemaValidationError("Review requires human approval")
    if request.correction or (pending and pending.request.review_id == request.review_id):
        if (not pending or pending.kind != "review" or pending.request.correction
                or request != replace(pending.request, correction=1) or dispatch.gate_suite != state.gate_suite):
            raise SchemaValidationError("Correction must preserve the original request and gate suite")
    if state.current_rounds:
        last = state.current_rounds[-1]
        if (last.billing_status == "charged" and last.output_candidate != request.candidate
                and not passed_repair(state, last.output_candidate)):
            raise SchemaValidationError("Review does not match repair output")
    history = state.superseded_candidates
    if request.candidate != state.candidate and state.candidate not in history:
        history = (*history, state.candidate)
    return replace(state, candidate=request.candidate, gate_suite=dispatch.gate_suite,
                   superseded_candidates=history,
                   pending=Pending("review", request), correction_error="", revision=state.revision + 1)


def repair_trigger(state: NodeState) -> ReviewRequest | None:
    """Use a prior rejection on explicit retry of its input or its verified failed integration.

    A new cycle resets the counters. The accepted review keeps its original ID, candidate and
    evidence. It can authorize a scoped repair, never approval of a later cycle.
    """
    if state.current_rounds and state.current_rounds[-1].failure_key:
        return None
    if state.pending:
        return state.pending.request if state.pending.kind == "repair" else None
    if not state.cycle or not state.unresolved or not state.reviews or state.merge_intent:
        return None
    last = state.reviews[-1]
    old = last.review.request.candidate
    current = state.candidate
    # An explicit retry changes the cycle and ID even if no writer produced a
    # replacement commit. Keep the most recent proven Git input for this rejection.
    anchor = next((r.output_candidate for r in reversed(state.rounds)
                   if r.failure_key and r.output_candidate and r.trigger_review_id == last.review.request.review_id
                   and r.output_candidate in state.superseded_candidates), old)
    if (last.effective_verdict in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK)
            and old.cycle < current.cycle and old in state.superseded_candidates
            and current == replace(anchor, cycle=state.cycle, candidate_id=current.candidate_id)):
        return last.review.request
    return None


def unwritten_amendment(state: NodeState) -> bool:
    """The last review asked to change the plan of this very commit, and no writer has come back from that since."""
    if not state.reviews or state.pending or registered_dispatch(state):
        return False
    last = state.reviews[-1]
    asked = last.review.request.candidate
    return (last.effective_verdict == VerdictKind.PLAN_AMENDMENT and asked.candidate_sha == state.candidate.candidate_sha
            and not any(r.output_candidate and (r.input_candidate == asked or r.input_candidate.cycle > asked.cycle)
                        for r in state.rounds))


def apply_round(state: NodeState, item: RepairRound) -> NodeState:
    """Register before dispatch, then seal or void the same round once."""
    charge = int(state.node.node_kind == "milestone" or item.trigger_review_id is not None)
    last = state.rounds[-1] if state.rounds else None
    if item.failure_key or (state.current_rounds and state.current_rounds[-1].failure_key):
        raise SchemaValidationError("A completed failed repair needs an explicit new cycle")
    active = registered_dispatch(state)
    if not active:
        request = repair_trigger(state)
        trigger = request.review_id if request else None
        if (type(item.round) is not int or item.round != len(state.rounds) + 1
                or item.input_candidate != state.candidate
                or (state.node.node_kind == "task" and request is None and
                    (state.unresolved or state.current_reviews or any(r.billing_status == "charged" for r in state.current_rounds)))
                or item.trigger_review_id != trigger or (state.pending and state.pending.kind != "repair")
                # An ordinary milestone fix closes no issue. The next review decides on those still open.
                or item.issue_ids != (tuple(i.id for i in state.unresolved) if request else ())
                or item.billing_status != "charged" or item.output_candidate or item.void_reason
                or item.attempts or item.receipt_key or item.changed_paths
                or (charge and state.repairs_used >= state.repair_limit)):
            raise SchemaValidationError("Invalid repair registration or exhausted limit")
        return replace(state, rounds=(*state.rounds, item), repairs_used=state.repairs_used + charge,
                       revision=state.revision + 1)
    if replace(item, attempts=(), changed_paths=(), receipt_key=None, output_candidate=None,
               billing_status="charged", void_reason=None) != last:
        raise SchemaValidationError("Repair does not match registered round")
    if item.billing_status == "voided" and (item.void_reason or "").strip() and not item.output_candidate:
        return replace(state, rounds=(*state.rounds[:-1], item), repairs_used=state.repairs_used - charge,
                       revision=state.revision + 1)
    if item.billing_status != "charged" or not item.output_candidate or item.void_reason:
        raise SchemaValidationError("Missing repair output or void reason")
    return replace(state, rounds=(*state.rounds[:-1], item), candidate=item.output_candidate,
                   gate_suite=None, pending=None, revision=state.revision + 1,
                   issues=tuple(replace(i, status=IssueStatus.PENDING_REVIEW) if i.status != IssueStatus.RESOLVED else i
                                for i in state.issues))


def _check_existing(state: NodeState, review: Review) -> list[Issue]:
    request = review.request
    required = set(request.required_issue_ids)
    reused = dict(request.reused)
    checks = {check.id: check for check in review.issue_checks}
    # A reviewer may explicitly reopen a reused item without rewriting the signed request.
    overrides = reused.keys() & checks.keys()
    for key in overrides:
        if checks[key].result != "reopened" or key in required:
            raise SchemaValidationError(f"Invalid reuse override for {key}")
        required.add(key)
    local = {issue.id: issue for issue in state.issues}
    children = dict(review.task_findings)
    if state.node.node_kind == "milestone" and any(key.startswith("milestone/") for key in required):
        prefix = f"milestone/{state.node.target_id}/"
        local = {prefix + key: issue for key, issue in local.items()}
    elif children and state.node.node_kind != "milestone":
        raise SchemaValidationError("Unexpected child issues")
    if (len(required) != len(request.required_issue_ids) + len(overrides) or len(checks) != len(review.issue_checks)
            or set(checks) != required or len(reused) != len(request.reused)
            or required.union(reused) != local.keys() | children.keys()):
        raise SchemaValidationError("Incomplete or duplicate issue checks")
    suite = state.gate_suite
    receipts = set(suite.receipt_ids) if suite and suite.passed else set()
    refs = {ref.id for ref in request.evidence}
    if len(refs) != len(request.evidence) or any(
        not ref.id.strip() or not ref.artifact_key.strip() or ref.kind not in ("change", "file", "gate")
        or (ref.kind == "gate" and ref.id not in receipts)
        for ref in request.evidence
    ):
        raise SchemaValidationError("Invalid candidate evidence")
    issues = []
    for key, issue in local.items():
        resolved = issue.status == IssueStatus.RESOLVED
        if key in reused:
            if not resolved or state.node.node_kind == "milestone" or reused[key] not in receipts:
                raise SchemaValidationError(f"Must recheck {issue.id}")
            if key not in overrides:
                issues.append(issue)
                continue
        check = checks[key]
        if not check.refs or not refs.issuperset(check.refs) or not check.evidence.strip():
            raise SchemaValidationError(f"Missing or invalid evidence for {issue.id}")
        if check.result not in ("resolved", "reopened" if resolved else "open"):
            raise SchemaValidationError(f"Invalid disposition for {issue.id}")
        status = IssueStatus(check.result)
        event = IssueEvent(
            request.review_id, state.candidate.candidate_id, review.reviewer, status,
            "resolved" if status == IssueStatus.RESOLVED else "regression" if resolved else "persistent",
            check.evidence, check.refs,
        )
        issues.append(replace(issue, status=status, history=(*issue.history, event)))
    linked = {issue.source_id: issue for issue in issues if issue.source_id}
    for key, finding in children.items():
        check = checks[key]
        if not check.refs or not refs.issuperset(check.refs) or not check.evidence.strip():
            raise SchemaValidationError(f"Missing or invalid evidence for {key}")
        if key in linked:
            if (linked[key].status == IssueStatus.RESOLVED) != (check.result == "resolved"):
                raise SchemaValidationError(f"Conflicting linked result for {key}")
        elif check.result != "resolved":
            event = IssueEvent(request.review_id, state.candidate.candidate_id, review.reviewer,
                               IssueStatus.OPEN, "regression" if check.result == "reopened" else "persistent",
                               check.evidence, check.refs)
            issues.append(Issue(f"B{len(issues) + 1:03d}", finding, IssueStatus.OPEN, (event,), key))
    return issues


def _merge_issues(state: NodeState, review: Review) -> tuple[Issue, ...]:
    issues = _check_existing(state, review)
    known = {issue.finding.identity: issue.id for issue in issues}
    added: dict[tuple[str, ...], int] = {}
    for finding in review.blocking_issues:
        if not finding.message.strip():
            raise SchemaValidationError("Empty finding")
        if _issue_tier(finding.tier) != "blocking":
            continue
        if not all(value.strip() for value in (
            finding.file, finding.category, finding.criterion, finding.suggested_fix, finding.verification
        )) or not (finding.symbol.strip() or (type(finding.line) is int and finding.line > 0)):
            raise SchemaValidationError("Incomplete blocker")
        if finding.identity in known:
            raise SchemaValidationError(f"Use existing ID {known[finding.identity]}")
        if finding.identity in added:
            index = added[finding.identity]
            original = issues[index].finding
            paths = tuple(dict.fromkeys((*original.related_paths, *finding.related_paths)))
            issues[index] = replace(issues[index], finding=replace(original, related_paths=paths))
            continue
        added[finding.identity] = len(issues)
        event = IssueEvent(review.request.review_id, state.candidate.candidate_id, review.reviewer,
                           IssueStatus.OPEN, "new_finding", finding.message)
        issues.append(Issue(f"B{len(issues) + 1:03d}", finding, IssueStatus.OPEN, (event,)))
    return tuple(issues)


def apply_review(state: NodeState, review: Review) -> NodeState:
    """Accept one normalized request atomically. Identical replay is a no-op even after later reviews."""
    request = review.request
    for previous in state.reviews:
        if previous.review.request.review_id == request.review_id:
            if previous.review == review:
                return state
            raise SchemaValidationError("Conflicting result for accepted review_id")
    if state.pending != Pending("review", request):
        raise SchemaValidationError("Stale or unexpected review request")
    if not review.summary.strip() or not isinstance(review.verdict, VerdictKind):
        raise SchemaValidationError("Invalid review summary or verdict")
    effective = review.verdict
    reason = ""
    issues = state.issues
    rejects = state.valid_rejects
    if effective == VerdictKind.PLAN_AMENDMENT:
        if review.issue_checks or review.blocking_issues:
            raise SchemaValidationError("Amendment cannot adjudicate issues")
        pending = Pending("amendment", request)
    else:
        if effective == VerdictKind.PASS and review.escalate_reason.strip():
            raise SchemaValidationError("PASS cannot request escalation")
        issues = _merge_issues(state, review)
        unresolved = [issue.id for issue in issues if issue.status != IssueStatus.RESOLVED]
        if unresolved:
            if effective == VerdictKind.PASS:
                raise SchemaValidationError(f"PASS with unresolved issues: {', '.join(unresolved)}")
            rejects += 1
            pending = Pending("repair", request)
        else:
            gate_ok = (state.gate_suite.passed and not request.no_commands if state.gate_suite else
                       request.no_commands is True and not review.resolved_deferral_ids)
            if (not gate_ok or not review.deferrals_verified
                    or review.delta_result not in ("related", "not_applicable")):
                raise SchemaValidationError("Incomplete pass evidence")
            if effective != VerdictKind.PASS:
                if not review.blocking_issues or review.escalate_reason.strip():
                    raise SchemaValidationError("Rejection without actionable issues")
                reason = "Only suggestions or known limitations remain"
                effective = VerdictKind.PASS
            rejects = 0
            pending = None
    accepted = AcceptedReview(review, effective, reason, state.gate_suite)
    return replace(state, issues=issues, reviews=(*state.reviews, accepted), pending=pending, correction_error="",
                   valid_rejects=rejects, revision=state.revision + 1)


def compatibility_projection(state: NodeState) -> dict[str, object] | None:
    """Produce fresh JSON-compatible fields for last_review_json / review_json."""
    if not state.reviews:
        return None
    accepted = state.reviews[-1]
    review = accepted.review
    known = [asdict(f) for f in review.blocking_issues if _issue_tier(f.tier) == "known_limitation"]
    suggestions = [f.message for f in review.blocking_issues if _issue_tier(f.tier) == "suggestion"]
    return {
        "target_id": state.node.target_id,
        "reviewer": review.reviewer,
        "verdict": accepted.effective_verdict.value,
        "summary": review.summary,
        "blocking_issues": [dict(asdict(i.finding), id=i.id) for i in state.unresolved],
        "known_limitations": known,
        "nitpicks": [*review.nitpicks, *suggestions],
        "escalate_reason": review.escalate_reason or None,
        "downgraded_from": review.verdict.value if accepted.downgrade_reason else None,
        "deferred_items": [item.to_dict() for item in review.deferred_items],
        "resolved_deferral_ids": list(review.resolved_deferral_ids),
    }


@dataclass(frozen=True)
class CriterionRef:
    id: str
    document_hash: str
    index: int
    text: str


@dataclass(frozen=True)
class Coverage:
    """A confirmed automated check, including the exact command and frozen clause."""
    criterion: CriterionRef
    command: str


@dataclass(frozen=True)
class IssueImpact:
    # False only after checking both rename endpoints, dependencies, tests, clauses and gates.
    affected: bool | None = None
    previous: Coverage | None = None
    receipt_id: str = ""


@dataclass(frozen=True)
class CandidateEvidence:
    candidate: Candidate
    refs: tuple[EvidenceRef, ...]
    gate_suite: GateSuite | None
    bindings: Mapping[str, Coverage]
    delta_present: bool = False
    suspicious_ids: tuple[str, ...] = ()
    delta_complete: bool = True
    repair_details: Mapping[str, Any] | None = None

    @property
    def receipts(self) -> set[str]:
        suite = self.gate_suite
        if not suite or suite.candidate != self.candidate or not suite.passed:
            return set()
        return {r.id for r in self.refs if r.kind == "gate" and r.id in suite.receipt_ids and r.artifact_key.strip()}


@dataclass(frozen=True)
class IssueSelection:
    required_issue_ids: tuple[str, ...]
    reused: tuple[tuple[str, str], ...]
    reasons: tuple[tuple[str, str], ...]


def _issue_index(state: NodeState, tasks: tuple[NodeState, ...]) -> dict[str, Issue]:
    if state.node.node_kind == "task":
        if tasks:
            raise SchemaValidationError("Tasks cannot have child reviews")
        return {i.id: i for i in state.issues}
    result = {f"milestone/{state.node.target_id}/{i.id}": i for i in state.issues}
    for task in tasks:
        if task.node.run_id != state.node.run_id or task.node.node_kind != "task":
            raise SchemaValidationError("Invalid milestone child")
        for issue in task.issues:
            key = f"task/{task.node.target_id}/{issue.id}"
            if key in result:
                raise SchemaValidationError(f"Duplicate child {key}")
            result[key] = issue
    return result


def select_required_issues(state: NodeState, evidence: CandidateEvidence,
                           impacts: Mapping[str, IssueImpact], tasks: tuple[NodeState, ...] = (),
                           bindings: tuple[CriterionBinding, ...] | None = None) -> IssueSelection:
    """Select before dispatch. The engine supplies all child states and verified impact facts."""
    required, reused, reasons = [], [], []
    receipts = evidence.receipts
    proven = {(a.review.request.review_id, key): proof
              for a in state.reviews if a.gate_suite and a.gate_suite.passed
              for key, receipt, proof in a.review.resolution_proofs if receipt in a.gate_suite.receipt_ids}
    changed = {path.casefold() for item in state.rounds
               if item.billing_status == "charged" and item.output_candidate == state.candidate
               for path in item.changed_paths}
    for key, issue in _issue_index(state, tasks).items():
        impact = impacts.get(key, IssueImpact())
        previous = impact.previous
        if state.node.node_kind == "milestone":
            reason = "milestone"
        elif issue.status != IssueStatus.RESOLVED:
            reason = issue.status.value
        elif (impact.affected is not False or issue.finding.file.casefold() in changed
              or any(p.path.casefold() in changed for p in issue.finding.related_paths)):
            reason = "affected_or_unknown"
        elif (evidence.candidate != state.candidate or evidence.gate_suite != state.gate_suite
              or proven.get((issue.last_review_id, key)) != previous
              or not previous or not previous.command.strip() or previous.criterion.id != issue.finding.criterion
              or not previous.criterion.document_hash.strip() or not previous.criterion.text.strip()
              or impact.receipt_id not in receipts or evidence.bindings.get(impact.receipt_id) != previous):
            reason = "missing_matching_receipt"
        elif bindings is not None and [b.gate_commands for b in bindings
                                       if b.confirmed and b.criterion_id == previous.criterion.id] != [[previous.command]]:
            reason = "unconfirmed_or_changed_command"
        else:
            reused.append((key, impact.receipt_id))
            reasons.append((key, "unchanged_and_reverified"))
            continue
        required.append(key)
        reasons.append((key, reason))
    return IssueSelection(tuple(required), tuple(reused), tuple(reasons))


@dataclass(frozen=True)
class ReviewContext:
    state: NodeState
    request: ReviewRequest
    reviewer: str
    artifact_key: str
    criteria: tuple[CriterionRef, ...]
    evidence: CandidateEvidence
    impacts: Mapping[str, IssueImpact]
    tasks: tuple[NodeState, ...] = ()
    scope_review: bool = False
    deferral_ids: tuple[str, ...] = ()
    deferrals_verified: bool = True
    bindings: tuple[CriterionBinding, ...] | None = None
    handoff_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReviewInvalid:
    error: str
    action: Literal["correct", "wait", "discard"]


def _text(value: object, field: str, *, optional: bool = False) -> str:
    if not isinstance(value, str) or (not optional and not value.strip()):
        raise SchemaValidationError(f"Invalid or missing {field}")
    return value


def _array(value: object, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise SchemaValidationError(f"Expected array: {field}")
    return value


def _objects(value: object, field: str) -> list[dict[str, Any]]:
    items = _array(value, field)
    if not all(isinstance(item, dict) for item in items):
        raise SchemaValidationError(f"Expected objects: {field}")
    return items


def _ids(value: object, field: str) -> tuple[str, ...]:
    ids = tuple(_text(item, field) for item in _array(value, field))
    if len(set(ids)) != len(ids):
        raise SchemaValidationError(f"Duplicate {field}")
    return ids


def _path(value: object, field: str) -> str:
    path = _text(value, field)
    if (path != path.strip() or re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', path)
            or any(not part or part.casefold() == ".git" or part.endswith((" ", "."))
                   or is_reserved_filename(part) for part in path.split("/"))):
        raise SchemaValidationError(f"Expected exact repository path: {field}")
    return path


def _finding(item: dict[str, Any], criteria: set[str]) -> Finding:
    if "id" in item:
        raise SchemaValidationError("New findings cannot assign an id")
    tier = _issue_tier(item.get("tier"))
    optional = tier != "blocking"
    message = _text(item.get("message"), "message")
    file = "" if optional and item.get("file", "") == "" else _path(item.get("file"), "file")
    line = item.get("line")
    symbol = _text(item.get("symbol", ""), "symbol", optional=True)
    if line is not None and (type(line) is not int or line <= 0):
        raise SchemaValidationError("Invalid line")
    if not optional and line is None and not symbol.strip():
        raise SchemaValidationError("Missing line or symbol")
    fields = {key: _text(item.get(key, ""), key, optional=optional)
              for key in ("category", "criterion", "suggested_fix", "verification")}
    if not optional and fields["criterion"] not in criteria:
        raise SchemaValidationError("Unknown criterion")
    paths = tuple(RelatedPath(_path(p.get("path"), "related_paths.path"), _text(p.get("reason"), "reason"))
                  for p in _objects(item.get("related_paths", []), "related_paths"))
    return Finding(file=file, message=message, line=line, symbol=symbol, related_paths=paths, tier=tier, **fields)


def _changes(raw: dict[str, Any], evidence: CandidateEvidence, issues: set[str],
             findings: tuple[Finding, ...]) -> tuple[ChangeCheck, ...]:
    delta = raw.get("delta_result")
    allowed = ("related", "unrelated") if evidence.delta_present else ("not_applicable",)
    if delta not in allowed or not evidence.delta_complete:
        raise SchemaValidationError("Invalid delta_result or incomplete delta")
    blocks = {r.id for r in evidence.refs if r.kind == "change"}
    if evidence.delta_present and not blocks:
        raise SchemaValidationError("Missing delta blocks")
    seen = set()
    checks = []
    for item in _objects(raw.get("change_checks"), "change_checks"):
        key = _text(item.get("id"), "change_checks.id")
        if not evidence.delta_present or key not in blocks or key in seen:
            raise SchemaValidationError("Unexpected or duplicate change_checks.id")
        seen.add(key)
        result = item.get("result")
        ids = _ids(item.get("issue_ids", []), "issue_ids")
        index = item.get("new_issue_index")
        if result not in ("related", "unrelated") or not issues.issuperset(ids):
            raise SchemaValidationError(f"Invalid change result or issue_ids for {key}")
        if "new_issue_index" in item:
            if (result != "unrelated" or type(index) is not int or not 0 <= index < len(findings)
                    or findings[index].tier != "blocking"):
                raise SchemaValidationError(f"Invalid new_issue_index for {key}")
        elif not ids:
            raise SchemaValidationError(f"Missing issue association for {key}")
        checks.append(ChangeCheck(key, result, _text(item.get("evidence"), f"{key}.evidence"), ids, index))
    missing = set(evidence.suspicious_ids) - seen
    if missing:
        raise SchemaValidationError(f"Missing change_checks: {sorted(missing)}")
    if (delta == "unrelated") != any(check.result == "unrelated" for check in checks):
        raise SchemaValidationError("delta_result contradicts change_checks")
    return tuple(checks)


def summary_deferrals(summary: str) -> tuple[DeferredScopeItem, ...]:
    items = []
    for line in summary.splitlines():
        if line.startswith("Scope deferred: "):
            parts = [part.strip() for part in line.removeprefix("Scope deferred: ").split("|")]
            if len(parts) != 3 or not all(parts):
                raise SchemaValidationError("Invalid scope deferral in summary")
            items.append(DeferredScopeItem(parts[0], parts[1], [], parts[2]))
    return tuple(items)


def _validate_payload(raw: dict[str, Any], ctx: ReviewContext) -> Review:
    state, request, evidence = ctx.state, ctx.request, ctx.evidence
    if raw.get("target_id") != state.node.target_id or raw.get("candidate_id") != state.candidate.candidate_id:
        raise SchemaValidationError("Incorrect target_id or candidate_id")
    if "repair_contract" in raw:
        require_contract(raw, has_state=True)
    if raw.get("review_id", request.review_id) != request.review_id:
        raise SchemaValidationError("Incorrect review_id")
    value = _text(raw.get("verdict"), "verdict")
    try:
        verdict = VerdictKind(value)
    except ValueError:
        raise SchemaValidationError("Invalid verdict enum") from None
    reason = raw.get("escalate_reason")
    reason = "" if reason is None else _text(reason, "escalate_reason", optional=True)
    if verdict == VerdictKind.PLAN_AMENDMENT:
        for field in ("blocking_issues", "issue_checks", "change_checks", "resolved_deferral_ids", "deferred_items",
                      "handoff_checks"):
            if raw.get(field, []) != []:
                raise SchemaValidationError(f"Amendment cannot adjudicate {field}")
        return Review(request, ctx.reviewer, verdict, _text(raw.get("summary", reason), "amendment reason"),
                      escalate_reason=reason, artifact_key=ctx.artifact_key)

    summary = _text(raw.get("summary"), "summary")
    if "confidence" in raw:
        confidence = raw["confidence"]
        try:
            if isinstance(confidence, bool) or not math.isfinite(float(confidence)):
                raise ValueError
        except (ValueError, TypeError, OverflowError) as exc:
            raise SchemaValidationError("confidence must be a finite number") from exc
    selection = select_required_issues(state, evidence, ctx.impacts, ctx.tasks, ctx.bindings)
    required = set(request.required_issue_ids)
    if (required != set(selection.required_issue_ids) or len(required) != len(request.required_issue_ids)
            or sorted(request.reused) != sorted(selection.reused)):
        raise SchemaValidationError(f"Incorrect required_issue_ids: expected {selection.required_issue_ids}")
    issues = _issue_index(state, ctx.tasks)
    evidence_ids = {r.id for r in evidence.refs}
    checks = []
    seen = set()
    for item in _objects(raw.get("issue_checks"), "issue_checks"):
        key = _text(item.get("id"), "issue_checks.id")
        result = item.get("result")
        if key in seen or key not in issues or (key not in required and result != "reopened"):
            raise SchemaValidationError("Unexpected or duplicate issue_checks.id")
        seen.add(key)
        resolved = issues[key].status == IssueStatus.RESOLVED
        if result not in ("resolved", "reopened" if resolved else "open"):
            raise SchemaValidationError(f"Invalid result for {key}")
        refs = _ids(item.get("refs"), f"{key}.refs")
        if not refs or not evidence_ids.issuperset(refs):
            raise SchemaValidationError(f"Invalid refs for {key}")
        checks.append(IssueCheck(key, result, refs, _text(item.get("evidence"), f"{key}.evidence")))
    if required - seen:
        raise SchemaValidationError(f"Missing issue_checks: {sorted(required - seen)}")

    criteria = {c.id for c in ctx.criteria if c.document_hash.strip() and c.text.strip() and c.id.strip()}
    if len(criteria) != len(ctx.criteria):
        raise SchemaValidationError("Incomplete or duplicate criterion references")
    for key, receipt in request.reused:
        if evidence.bindings[receipt].criterion not in ctx.criteria:
            raise SchemaValidationError(f"Stale criterion for {key}")
    findings = tuple(_finding(item, criteria) for item in _objects(raw.get("blocking_issues"), "blocking_issues"))
    known = {issue.finding.identity: key for key, issue in issues.items()}
    for finding in findings:
        if finding.identity in known:
            raise SchemaValidationError(f"Use existing ID {known[finding.identity]}")
    changes = _changes(raw, evidence, set(issues), findings)
    unresolved = {c.id for c in checks if c.result != "resolved"}
    for change in changes:
        if (change.result == "unrelated" and change.new_issue_index is None
                and unresolved.isdisjoint(change.issue_ids)):
            raise SchemaValidationError(f"Unrelated change {change.id} requires an unresolved issue")
    nitpicks = tuple(_text(n, "nitpicks") for n in _array(raw.get("nitpicks", []), "nitpicks"))
    deferred = tuple(DeferredScopeItem.from_dict(d) for d in _objects(raw.get("deferred_items", []), "deferred_items"))
    if ctx.scope_review:
        if any(not item.suggested_paths for item in deferred):
            raise SchemaValidationError("Structured deferrals require suggested_paths")
        deferred += summary_deferrals(summary)
    if deferred and (not ctx.scope_review or state.node.node_kind != "task"
                     or any(d.criterion_ref not in criteria for d in deferred)):
        raise SchemaValidationError("Unexpected deferred_items or criterion_ref")
    for item in deferred:
        for path in item.suggested_paths:
            _path(path, "suggested_paths")
    confirmed = _ids(raw.get("resolved_deferral_ids", []), "resolved_deferral_ids")
    if ((confirmed or ctx.deferral_ids) and state.node.node_kind != "milestone"
            or not set(ctx.deferral_ids).issuperset(confirmed) or set(confirmed).intersection(issues)):
        raise SchemaValidationError("Unexpected resolved_deferral_ids")
    handoffs: dict[str, IssueCheck] = {}
    for item in _objects(raw.get("handoff_checks", []), "handoff_checks"):
        key = _text(item.get("id"), "handoff_checks.id")
        refs = _ids(item.get("refs"), f"{key}.refs")
        if (key not in ctx.handoff_ids or key in handoffs or state.node.node_kind != "milestone"
                or item.get("result") != "resolved" or not refs or not evidence_ids.issuperset(refs)):
            raise SchemaValidationError("Invalid handoff review evidence")
        handoffs[key] = IssueCheck(key, "resolved", refs, _text(item.get("evidence"), f"{key}.evidence"))
    if (verdict == VerdictKind.PASS or not unresolved and not any(f.tier == "blocking" for f in findings)):
        if set(ctx.handoff_ids) != handoffs.keys():
            raise SchemaValidationError(f"Missing handoff_checks: {sorted(set(ctx.handoff_ids) - handoffs.keys())}")
    verified = ctx.deferrals_verified and sorted(confirmed) == sorted(ctx.deferral_ids)
    if ctx.scope_review and not deferred and "deferred_items" not in raw and not unresolved and not any(
        f.tier == "blocking" for f in findings
    ):
        raise SchemaValidationError("Missing deferred_items")
    proofs = []
    for check in checks:
        if check.result != "resolved":
            continue
        for receipt in check.refs:
            proof = evidence.bindings.get(receipt)
            if (receipt in evidence.receipts and proof and proof.criterion.id == issues[check.id].finding.criterion
                    and proof.criterion in ctx.criteria
                    and (ctx.bindings is None or any(b.confirmed and b.criterion_id == proof.criterion.id
                                                    and b.gate_commands == [proof.command] for b in ctx.bindings))):
                proofs.append((check.id, receipt, proof))
                break
    return Review(
        request, ctx.reviewer, verdict, summary, findings, tuple(checks), nitpicks, reason, ctx.artifact_key,
        raw["delta_result"], verified, changes, confirmed, deferred,
        tuple((key, issue.finding) for key, issue in issues.items() if key.startswith("task/")),
        tuple(proofs), tuple(handoffs.values()),
    )


def _review_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            field = key if len(key) <= 48 and key.isascii() and key.isidentifier() else "<invalid key>"
            raise SchemaValidationError(f"Duplicate review field: {field}")
        obj[key] = value
    return obj


def validate_review(raw: str | dict[str, Any], context: ReviewContext) -> Review | ReviewInvalid:
    """Dry-run the immutable transition. Only persist a returned Review via apply_review."""
    state, request, evidence = context.state, context.request, context.evidence
    if (state.pending != Pending("review", request) or evidence.candidate != state.candidate
            or evidence.refs != request.evidence or evidence.gate_suite != state.gate_suite):
        return ReviewInvalid("Stale request or candidate evidence", "discard")
    try:
        if isinstance(raw, str):
            # Do not salvage a nested object from a damaged JSON document or array.
            raw.encode("utf-8")
            document = raw.strip()
            if document.startswith("```"):
                opening, _, body = document.partition("\n")
                if opening.strip().lower() not in ("```", "```json") or not body.endswith("```"):
                    raise SchemaValidationError("Invalid review fence")
                document = body[:-3]
            raw = json.loads(document, object_pairs_hook=_review_object)
        if not isinstance(raw, dict):
            raise SchemaValidationError("Expected review object")
        # Escaped lone surrogates survive JSON decoding but cannot enter SQLite.
        json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")
        review = _validate_payload(raw, context)
        apply_review(state, review)
        return review
    except (ValueError, RecursionError) as exc:
        error = str(exc)[:256] if isinstance(exc, SchemaValidationError) else "Invalid review JSON or encoding"
        return ReviewInvalid(error, "wait" if request.correction else "correct")


def _strip_windows_extended_prefix(text: str) -> str:
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _normalize_workspace_path(path: str | Path) -> str:
    text = _strip_windows_extended_prefix(str(path))
    if not text:
        return ""
    try:
        resolved = str(Path(text).resolve())
    except OSError:
        resolved = text
    return os.path.normcase(_strip_windows_extended_prefix(resolved))


def _same_workspace_path(a: str | Path, b: str | Path) -> bool:
    if not str(a) or not str(b):
        return str(a) == str(b)
    return _normalize_workspace_path(a) == _normalize_workspace_path(b)


def choose_repair(state: NodeState, routing: RepairRouting, *, self_heal: bool = False) -> RepairDecision:
    """Plan one dispatch. Re-run with fresh control and availability after any wait.

    Only the caller may register a round or record an actual dispatch. A confirmed
    launch constrains each live route to the original targets and their order.
    """
    if routing.control:
        return RepairDecision("stop", routing.control)
    if state.repairs_used >= state.repair_limit:
        return RepairDecision("stop", "budget_exhausted")
    trigger = repair_trigger(state)
    if (not trigger or (state.pending and not state.valid_rejects) or not state.reviews
            or state.reviews[-1].review.request != trigger
            or state.reviews[-1].effective_verdict not in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK)
            or registered_dispatch(state)):
        return RepairDecision("stop", "no_pending_rejection")

    milestone = state.node.node_kind == "milestone"
    auth = routing.authorization
    start = repair_start(state, routing, self_heal=self_heal)
    if not start:
        return RepairDecision("stop", "no_executor")
    live = preview_repair(routing, milestone=milestone)
    frozen = routing.confirmed or live
    if frozen.version != live.version or not _same_workspace_path(frozen.authorization.workspace, auth.workspace):
        return RepairDecision("stop", "authorization_changed")
    original = _primary_seat(frozen.authorization, milestone)
    if (original and original.target != start
            and _locked(original, _execution_seats(frozen.authorization), milestone)):
        return RepairDecision("stop", "locked")
    slot = next((s for s in frozen.slots if s.start == start), None)
    current = next((s for s in live.slots if s.start == start), None)
    if slot and not current and routing.writer == start and start in routing.tried:
        # A revoked effort is still the historical writer. Reconstruct its
        # comparison slot from the frozen origin, never its ability to execute.
        seats = _execution_seats(auth)
        for source in seats:
            base = source.target
            if (base != start and replace(base, effort=start.effort) == start
                    and any(s.start == base and any(o.target == start for o in s.upgrades)
                            for s in frozen.slots)
                    and any(replace(t, effort=start.effort) == start for t in routing.availability)):
                current = _repair_slot(replace(source, target=start), seats, routing, milestone)
                break
    if not slot or not current:
        return RepairDecision("stop", "unauthorized_writer")

    major = bool(state.valid_rejects) and state.reviews[-1].effective_verdict == VerdictKind.MAJOR_REWORK
    regression = routing.regression and routing.regression.verified(state, routing.receipts)
    escalation = not self_heal and (major or regression or state.valid_rejects >= 2)
    locked = bool(original and _locked(original, _execution_seats(frozen.authorization), milestone))
    if escalation:
        if locked or "locked" in (slot.restriction, current.restriction):
            return RepairDecision("stop", "locked")
        reason = "major_rework" if major else "regression" if regression else "repeated_rejection"
        takeover = major and not milestone and start.role != auth.escalate_role
        allowed = slot.takeovers if takeover else slot.upgrades
        valid = current.takeovers if takeover else current.upgrades
        tried = {t.level for t in routing.tried}
        options = [o for o in allowed if o in valid and (
            o.target.level not in tried or (takeover and o.target.level == start.level))]
        if not options:
            return RepairDecision("stop", current.restriction or slot.restriction or
                                  ("levels_exhausted" if allowed else "no_eligible_upgrade"))
    else:
        reason = "self_heal" if self_heal else "minor_fix"
        options = [RepairOption(start)]
        if not locked:
            options.extend(RepairOption(t, availability_fallback=True)
                           for t in slot.fallbacks if t in current.fallbacks)

    planned = options[0].target
    waiting = None
    for option in options:
        status = routing.availability.get(option.target, "unavailable")
        if status == "ready":
            return RepairDecision("dispatch", reason, option, planned)
        if escalation and status in ("busy", "cooldown"):
            # A temporary wait cannot authorize skipping a supported rung.
            return RepairDecision("wait", status, planned=planned,
                                  wait_target=option.target if option.target != planned else None)
        if status in ("cooldown", "busy") and not waiting:
            waiting = RepairDecision("wait", status, planned=planned,
                                     wait_target=option.target if option.target != planned else None)
    if waiting:
        return waiting
    return RepairDecision("stop", "unavailable", planned=planned)


# Repair routing, recovery and worker scope live in sibling modules; re-exported here.
from .repair_routing import *  # noqa: E402,F401,F403
from .repair_routing import _execution_seats, _locked, _primary_seat, _repair_slot  # noqa: E402,F401
from .repair_recovery import *  # noqa: E402,F401,F403
from .repair_scope import *  # noqa: E402,F401,F403
