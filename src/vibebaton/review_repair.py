"""Versioned, immutable review ledger and its JSON representation."""
from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import Any, Iterable, Literal, Mapping

from .allocation import _BUDGET_PREFERENCES, _EFFORT_ORDER
from .config import _LEGACY_CLAUDE_MODEL_IDS
from .model_catalog import CLAUDE_MODEL_ALIASES, ModelCatalogEntry, find_catalog_model, is_auto_adoptable
from .model_speed import split_speed, with_speed
from .panel_ranking import model_rank
from .schemas import CriterionBinding, DeferredScopeItem, SchemaValidationError, TaskTier, VerdictKind, _issue_tier, is_reserved_filename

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
        if last.billing_status == "charged" and last.output_candidate != request.candidate:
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
                or item.issue_ids != tuple(i.id for i in state.unresolved)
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


# Repair routing. The caller resolves roles and effective pins, supplies the
# workspace catalog and validates executable templates. No discovery or I/O.
def canonical_repair_model(provider: str, model: str) -> str:
    if provider == "claude_sub":
        return CLAUDE_MODEL_ALIASES.get(model, _LEGACY_CLAUDE_MODEL_IDS.get(model, model))
    return model


@dataclass(frozen=True)
class RepairTarget:
    role: str
    provider: str
    model: str
    effort: str = ""
    speed: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "model", canonical_repair_model(self.provider, self.model))
        if not all((self.role, self.provider, self.model)) or "@" in self.model or self.effort not in _EFFORT_ORDER:
            raise SchemaValidationError("Invalid repair target")
        if self.speed and (not self.effort or not re.fullmatch(r"[a-zA-Z0-9_-]+", self.speed)):
            raise SchemaValidationError("Speed requires an effort")

    @classmethod
    def from_spec(cls, role: str, provider: str, spec: str) -> RepairTarget:
        if not isinstance(spec, str) or not re.fullmatch(
                r"[A-Za-z0-9._:/+][A-Za-z0-9._:/+-]*(?:@[a-z]+(?:[+][A-Za-z0-9_-]+)?)?", spec):
            raise SchemaValidationError("Invalid repair target")
        base, speed = split_speed(spec)
        model, _, effort = base.partition("@")
        return cls(role, provider, model, effort, speed)

    @property
    def spec(self) -> str:
        return with_speed(self.model + ("@" + self.effort if self.effort else ""), self.speed)

    @property
    def level(self) -> tuple[str, str]:
        return self.model, self.effort


SeatSource = Literal["scene", "lineup", "default", "pinned", "node", "retry"]
AllocationSource = Literal["primary", "fallback", "plan"]
SeatPurpose = Literal["execute", "core", "expert", "review"]


@dataclass(frozen=True)
class RepairSeat:
    target: RepairTarget
    source: SeatSource
    purpose: SeatPurpose = "execute"
    fallback: bool = False
    allocated: bool = False
    allocation_source: AllocationSource = "primary"
    shadowed_pin: bool = False


@dataclass(frozen=True)
class RepairAuthorization:
    workspace: str
    seats: tuple[RepairSeat, ...]  # confirmed order, including fallback seats
    allow_repair_effort_step_up: bool = False
    escalate_role: str = "critical_executor"
    lineup_digest: str = ""
    scenes_digest: str = ""
    exclusions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.workspace or type(self.allow_repair_effort_step_up) is not bool:
            raise SchemaValidationError("Invalid repair authorization")


@dataclass(frozen=True)
class RepairCapability:
    """Provider-specific facts from one Studio directory and one resolved board."""
    tier: str = ""
    rank: int | None = None
    adoptable: bool = False
    efforts: tuple[str, ...] = ()
    speeds: tuple[str, ...] = ()

    def supports(self, target: RepairTarget) -> bool:
        return (self.adoptable and (not target.effort or target.effort in self.efforts)
                and (not target.speed or target.speed in self.speeds))


@dataclass(frozen=True)
class RegressionProof:
    """Engine-verified receipts or causal finding, bound to the accepted review."""
    review_id: str
    previous_pass: str = ""
    current_failure: str = ""
    changed_path: str = ""
    violation: str = ""

    def causal_issue(self, state: NodeState) -> str:
        """Resolve an accepted change explanation to one unresolved issue."""
        review = state.reviews[-1].review
        changes = {ref.id for ref in review.request.evidence if ref.kind == "change"}
        if self.changed_path not in state.rounds[-1].changed_paths or not changes:
            return ""
        # Bind the reviewer’s explanation to the finding, not just its file.
        # The change and the observed consequence must both be described.
        references = {ref.id for ref in review.request.evidence}
        token = r"[A-Za-z0-9_-]+"
        cited = changes.intersection(re.findall(token, self.violation))

        def detail(text: str) -> str:
            text = re.sub(token, lambda m: " " if m[0] in references else m[0], text)
            return " ".join(text.casefold().split()).strip(" .:,-，。：")

        explanation = detail(self.violation)
        if not re.search(r"[^\W\d_]{2,}", explanation):
            return ""
        matches = []
        for issue in state.unresolved:
            if issue.finding.file != self.changed_path:
                continue
            checked = any(check.id == issue.id and check.evidence == self.violation
                          and changes.intersection(check.refs) for check in review.issue_checks)
            statement = explanation
            if not checked:
                if not (cited and issue.finding in review.blocking_issues and review.escalate_reason == self.violation):
                    continue
                # An abbreviated reason may refer to a longer finding only if
                # that finding itself cites this exact change and explanation.
                message = issue.finding.message
                behavior = detail(message)
                if self.violation in message and explanation != behavior:
                    statement = behavior
                elif behavior not in statement:
                    # Allow active/passive phrasing, but preserve the concrete
                    # affected entity (including single-letter identifiers).
                    words = set(re.findall(r"\w+", behavior)) - {"is", "was", "are", "the", "be", "to"}
                    actual = set(re.findall(r"\w+", statement))
                    if len(words) < 2 or not all(w in actual or (len(w) >= 7 and any(
                            t.startswith(w[:6]) for t in actual)) for w in words):
                        continue
            relation = re.search(r"\b(?:caus(?:es|ed|ing)|leads? to|led to|so|allowing|because|"
                                 r"resulting in|therefore|and now|now)\b|导致|造成|从而|因此|使得|以致|->|→", statement)
            if not relation:
                continue
            cause, effect = statement[:relation.start()], statement[relation.end():]
            if relation[0] == "because":
                cause, effect = effect, cause
            # Require an action on the cited change, not merely a symptom
            # containing a causal connector ("is now broken").
            action = re.search(
                r"\b(?:(?:add|switch|reorder|invert|bypass|alter|clear|revert|start)(?:s|es|ed|ing)?|"
                r"(?:remov|delet|chang|replac|renam|mov|introduc|disabl|enabl|overrid)(?:e|es|ed|ing)|"
                r"(?:re)?set(?:s|ting)?|(?:drop|skip|stop)(?:s|ped|ping)?|omit(?:s|ted|ting)?|"
                r"modif(?:y|ies|ied|ying)|rewrit(?:e|es|ing|ten)|rewrote|overrode)\b"
                r"|新增|添加|移除|删除|删去|改为|更改|改动|修改|替换|引入|跳过|绕过|禁用|开启|调整|取消|移到|覆盖",
                cause)
            if (action and re.search(r"[^\W\d_]{2,}", cause[:action.start()] + cause[action.end():])
                    and re.search(r"[^\W\d_]{2,}", effect)):
                matches.append(issue.id)
        return matches[0] if len(matches) == 1 else ""

    def verified(self, state: NodeState, receipts: tuple[Mapping[str, Any], ...] = ()) -> bool:
        if not state.rounds or not state.reviews:
            return False
        review = state.reviews[-1].review
        item = state.rounds[-1]
        if (review.request.review_id != self.review_id or review.request.candidate != state.candidate
                or item.billing_status != "charged" or item.output_candidate != state.candidate
                or item.input_candidate.cycle != state.cycle
                or item.input_candidate.candidate_sha == state.candidate.candidate_sha):
            return False
        if self.changed_path or self.violation:
            return bool(self.causal_issue(state))
        if not self.previous_pass.strip() or not self.current_failure.strip():
            return False

        def command(candidate: Candidate, key: str, passed: bool) -> str:
            matches = [r for r in receipts if r.get("candidate") == asdict(candidate)
                       and r.get("scope") == state.node.node_kind and r.get("target_id") == state.node.target_id
                       and r.get("receipt_id") == key and r.get("gate_suite_id")]
            if len(matches) != 1:
                return ""
            result = matches[0]
            if not passed:
                suite = state.reviews[-1].gate_suite
                if (not suite or suite.passed or suite.gate_suite_id != result["gate_suite_id"]
                        or key not in suite.receipt_ids):
                    return ""
            code = result.get("exit_code")
            if (type(code) is not int or (code == 0) != passed or result.get("passed") is not passed
                    or result.get("environment_error")):
                return ""
            return result.get("command", "")

        previous = command(item.input_candidate, self.previous_pass, True)
        return bool(isinstance(previous, str) and previous.strip()
                    and previous == command(state.candidate, self.current_failure, False))


@dataclass(frozen=True)
class RepairOption:
    target: RepairTarget
    role_takeover: bool = False
    capability_upgrade: bool = False
    availability_fallback: bool = False


@dataclass(frozen=True)
class RepairSlot:
    start: RepairTarget
    upgrades: tuple[RepairOption, ...]
    takeovers: tuple[RepairOption, ...]
    fallbacks: tuple[RepairTarget, ...]
    highest_effort: str
    restriction: str = ""
    unavailable_reason: str = ""
    verified_capability: bool = False


@dataclass(frozen=True)
class RepairSnapshot:
    authorization: RepairAuthorization
    slots: tuple[RepairSlot, ...]
    version: int = 1
    generated_at: str = field(default="", compare=False)


def decode_repair_snapshot(raw: Mapping[str, Any]) -> RepairSnapshot:
    """Restore a server-generated preview from the run ledger."""
    def option(value: dict[str, Any]) -> RepairOption:
        return RepairOption(**{**value, "target": RepairTarget(**value["target"])})

    auth = raw["authorization"]
    seats = tuple(RepairSeat(**{**s, "target": RepairTarget(**s["target"])}) for s in auth["seats"])
    slots = tuple(RepairSlot(
        RepairTarget(**s["start"]), tuple(map(option, s["upgrades"])), tuple(map(option, s["takeovers"])),
        tuple(RepairTarget(**t) for t in s["fallbacks"]), s["highest_effort"], s["restriction"], s.get("unavailable_reason", ""),
        s.get("verified_capability", False),
    ) for s in raw["slots"])
    return RepairSnapshot(RepairAuthorization(**{**auth, "seats": seats, "exclusions": tuple(auth.get("exclusions", ()))}), slots, raw["version"])


def repair_snapshot_changed(previous: RepairSnapshot, current: RepairSnapshot) -> bool:
    """Compare independently rebuilt, typed previews; timestamps carry no authority."""
    return previous != current


@dataclass(frozen=True)
class RepairRouting:
    authorization: RepairAuthorization
    catalog: tuple[ModelCatalogEntry, ...]
    # Only template-validated, writable CLI targets appear here. Missing = unavailable.
    availability: Mapping[RepairTarget, Literal["ready", "cooldown", "busy", "unavailable"]]
    writer: RepairTarget | None = None  # actual last writer, never reviewer or planned target
    tried: tuple[RepairTarget, ...] = ()  # actual attempts in this cycle
    domain: str = ""  # empty for mixed/unknown domains
    ranking: Mapping[str, Any] | None = None
    budget_profile: Literal["eco", "balanced", "max_quality"] = "balanced"
    tier: TaskTier = TaskTier.ROUTINE
    control: Literal["stop", "pause", "permission", "limit", "unknown_write"] | None = None
    regression: RegressionProof | None = None
    confirmed: RepairSnapshot | None = None
    unverifiable: frozenset[RepairTarget] = frozenset()
    unavailable_reasons: Mapping[RepairTarget, str] = field(default_factory=dict)
    receipts: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class RepairDecision:
    action: Literal["dispatch", "wait", "stop"]
    reason: str
    option: RepairOption | None = None
    planned: RepairTarget | None = None
    wait_target: RepairTarget | None = None


def repair_capability(target: RepairTarget, routing: RepairRouting) -> RepairCapability:
    from .scene_mode import SCENE_BOARDS

    provider = target.provider
    entry = find_catalog_model(provider, target.model, routing.catalog)
    if not entry:
        return RepairCapability()
    board = SCENE_BOARDS.get(routing.domain)
    rank = model_rank(routing.ranking, board, entry) if board else None
    source = entry.get("effort_sources", {}).get(provider)
    efforts = entry.get("provider_efforts", {}).get(provider, []) if source in ("cli_models", "cli_declared") else []
    return RepairCapability(entry["cost_tier"], rank, is_auto_adoptable(provider, entry),
                            tuple(efforts), tuple(entry.get("provider_speeds", {}).get(provider, [])))


_SOURCE_ORDER = ("retry", "node", "scene", "lineup", "pinned", "default")
_COST_ORDER = ("eco", "standard", "flagship")


def _execution_seats(auth: RepairAuthorization) -> tuple[RepairSeat, ...]:
    return tuple(dict.fromkeys(sorted(
        (s for s in auth.seats if s.purpose != "review" and s.target.provider != "host_native"
         and s.target.role not in ("milestone_reviewer", "micro_orchestrator",
                                   "tactical_planner", "brainstorm_and_final_gate")
         and not s.target.provider.endswith("_http")),
        key=lambda s: _SOURCE_ORDER.index(s.source),
    )))


def _locked(seat: RepairSeat, seats: tuple[RepairSeat, ...], milestone: bool) -> bool:
    if seat.source == "retry":
        return milestone or any(s.source in ("node", "pinned") or s.shadowed_pin for s in seats)
    return seat.source in ("node", "pinned") or seat.shadowed_pin


def _primary_seat(auth: RepairAuthorization, milestone: bool) -> RepairSeat | None:
    seats = _execution_seats(auth)
    for seat in seats:
        if seat.fallback:
            continue
        if seat.source in ("node", "retry", "pinned"):
            return seat
        if milestone and seat.target.role == auth.escalate_role:
            return seat
        if not milestone and seat.purpose == "execute":
            return seat
    return None


def _repair_slot(seat: RepairSeat, seats: tuple[RepairSeat, ...], routing: RepairRouting,
                 milestone: bool) -> RepairSlot:
    start = seat.target
    auth = routing.authorization
    if _locked(seat, seats, milestone):
        return RepairSlot(start, (), (), (), start.effort, "locked")
    fixed = seat.source in ("scene", "lineup") or (
        seat.source == "retry" and any(s.source in ("scene", "lineup") and s.target.role == start.role
                                       for s in seats))
    expert = milestone or start.role == auth.escalate_role
    base = repair_capability(start, routing)
    upgrades: list[RepairOption] = []
    highest = start.effort
    restriction = ""
    if fixed and not auth.allow_repair_effort_step_up:
        restriction = "fixed_effort"
    elif not start.effort or start in routing.unverifiable:
        restriction = "unknown_effort"
    else:
        for effort in _EFFORT_ORDER[_EFFORT_ORDER.index(start.effort) + 1:]:
            target = replace(start, effort=effort)
            if target in routing.availability and target not in routing.unverifiable and base.supports(target):
                upgrades.append(RepairOption(target, capability_upgrade=True))
                highest = effort

    preferences, _ = _BUDGET_PREFERENCES[routing.budget_profile, routing.tier]
    ranked: list[tuple[tuple[int, float, int, int, str], RepairOption]] = []
    fallbacks: list[RepairTarget] = []
    for index, other in enumerate(seats):
        target = other.target
        if target == start or target not in routing.availability or other.source in ("node", "retry", "pinned"):
            continue
        same = target.model == start.model
        takeover = not expert and target.role == auth.escalate_role
        cap = repair_capability(target, routing)
        higher = same and target.effort != start.effort
        if (higher and seat.source == "scene" and other.source in ("lineup", "default")
                and target.role == start.role and cap.supports(target) and target not in routing.unverifiable):
            # A confirmed lineup can replace a revoked scene at its own configured effort.
            fallbacks.append(target)
            continue
        if higher and (not takeover or not start.effort or not cap.supports(target)
                       or target in routing.unverifiable or _EFFORT_ORDER.index(target.effort)
                       <= _EFFORT_ORDER.index(start.effort) or (start.speed and target.speed != start.speed)):
            continue
        if (not same or target.provider != start.provider) and (
                target in routing.unverifiable or not cap.supports(target)):
            continue
        if target.role == start.role and (other.fallback or (
                seat.source == "scene" and other.source in ("lineup", "default"))):
            fallbacks.append(target)
        if not takeover and other.purpose != "core" and not (expert and other.fallback and target.role == start.role):
            continue
        if expert and (fixed or target.role != start.role):
            continue
        if base.tier and cap.tier and _COST_ORDER.index(cap.tier) < _COST_ORDER.index(base.tier):
            continue
        stronger = higher
        if not same and base.rank is not None and cap.rank is not None:
            if cap.rank > base.rank:
                continue
            stronger = cap.rank < base.rank
        if not stronger and (not takeover or (other.purpose == "core" and not same)):
            continue
        option = RepairOption(target, takeover, stronger)
        priority = 0 if other.purpose == "core" else 2 if other.fallback else 1
        key = (priority, cap.rank if cap.rank is not None else math.inf,
               preferences.index(cap.tier) if cap.tier else len(preferences), index, target.spec)
        ranked.append((key, option))
    ordered = tuple(dict.fromkeys(option for _, option in sorted(ranked, key=lambda pair: pair[0])))
    takeovers = tuple(o for o in ordered if o.role_takeover)
    upgrades.extend(o for o in ordered if o.target.model != start.model or o.capability_upgrade)
    return RepairSlot(start, tuple(upgrades), takeovers,
                      tuple(dict.fromkeys(fallbacks)), highest, restriction)


def preview_repair(routing: RepairRouting, *, milestone: bool = False) -> RepairSnapshot:
    """Freeze each reachable starting level, including levels reached after a step."""
    auth = routing.authorization
    seats = _execution_seats(auth)
    slots: dict[RepairTarget, RepairSlot] = {}
    explicit = {s.target for s in seats}
    for seat in seats:
        if seat.target in slots:
            continue
        slot = _repair_slot(seat, seats, routing, milestone)
        slots[seat.target] = replace(
            slot, unavailable_reason=routing.unavailable_reasons.get(seat.target, ""),
            verified_capability=(seat.target not in routing.unverifiable
                                 and repair_capability(seat.target, routing).supports(seat.target)),
        )
        for option in slot.upgrades:
            if (option.target not in explicit and option.target not in slots
                    and option.target.role == seat.target.role and option.target.model == seat.target.model):
                raised = replace(seat, target=option.target)
                slots[raised.target] = _repair_slot(raised, seats, routing, milestone)
    return RepairSnapshot(auth, tuple(slots.values()))


def repair_start(state: NodeState, routing: RepairRouting, *, self_heal: bool = False) -> RepairTarget | None:
    """Identify the effective writer or overriding lock for both selection and evidence."""
    milestone = state.node.node_kind == "milestone"
    primary = _primary_seat(routing.authorization, milestone)
    if primary and (not routing.writer or _locked(primary, _execution_seats(routing.authorization), milestone)
                    or (primary.source == "retry" and not self_heal and not state.repairs_used)):
        return primary.target
    return routing.writer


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
    if frozen.version != live.version or frozen.authorization.workspace != auth.workspace:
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


RepairOperation = Literal["create", "modify", "delete", "rename"]
_OPERATIONS = ("create", "modify", "delete", "rename")


@dataclass(frozen=True)
class RepairBaseline:
    candidate: Candidate  # fixed input, including across self-heals
    round: int

    def __post_init__(self) -> None:
        if type(self.round) is not int or self.round < 1:
            raise SchemaValidationError("Invalid repair round")


@dataclass(frozen=True)
class ExactGrant:
    node: NodeKey
    cycle: int
    path: str
    operation: RepairOperation
    issue_id: str


@dataclass(frozen=True)
class OuterScope:
    """Caller supplies effective plan patterns and only live, approved grants.

    For a milestone union the effective task patterns and historical fallback
    files of tasks without a whitelist. Never inherit task grants.
    """
    allowed_paths: tuple[str, ...] = ()
    delivery_files: tuple[str, ...] = ()
    grants: tuple[ExactGrant, ...] = ()
    protected: tuple[str, ...] = ()  # preset files, shared roots, unsafe links

    def permits(self, candidate: Candidate, path: str, operation: RepairOperation, issue_id: str = "") -> bool:
        from .git_ops import _is_ephemeral_artifact, _matches_any_glob

        folded = _path(path, "scope").casefold()
        if _is_ephemeral_artifact(folded) or any(
            folded == p.casefold() or folded.startswith(p.casefold() + "/") for p in self.protected
        ):
            return False
        fallback = not self.allowed_paths or candidate.node.node_kind == "milestone"
        return (_matches_any_glob(path, list(self.allowed_paths))
                or (fallback and path in self.delivery_files)
                or (bool(issue_id) and ExactGrant(candidate.node, candidate.cycle, path, operation, issue_id) in self.grants))


@dataclass(frozen=True)
class RepairPath:
    issue_id: str
    path: str
    operation: RepairOperation
    reason: str


@dataclass(frozen=True)
class ScopeRequest:
    baseline: RepairBaseline
    missing: tuple[RepairPath, ...]


@dataclass(frozen=True)
class RepairScope:
    """All requested entries are necessary. Resolve missing authority before dispatch."""
    baseline: RepairBaseline
    outer: OuterScope
    issue_ids: tuple[str, ...]
    paths: tuple[RepairPath, ...]

    def __post_init__(self) -> None:
        ids = {_text(i, "issue_id") for i in self.issue_ids}
        if not ids or len(ids) != len(self.issue_ids) or ids != {p.issue_id for p in self.paths}:
            raise SchemaValidationError("Empty or incomplete repair scope")
        names: dict[str, str] = {}
        for p in self.paths:
            _text(p.reason, "path reason")
            if p.operation not in _OPERATIONS or not self.outer.permits(self.baseline.candidate, p.path, p.operation, p.issue_id):
                raise SchemaValidationError(f"Outside repair authority: {p.path}")
            if names.setdefault(p.path.casefold(), p.path) != p.path:
                raise SchemaValidationError(f"Ambiguous repair path: {p.path}")

    @property
    def allowed_files(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p.path for p in self.paths))


def repair_worker_input(state: NodeState, scope: RepairScope, criteria: tuple[CriterionRef, ...],
                        *, goal: str, gate_result: str, children: tuple[NodeState, ...] = (),
                        bindings: tuple[CriterionBinding, ...] = (), approvals: tuple[str, ...] = (),
                        known_limitations: tuple[str, ...] = (), commands: tuple[str, ...] = (),
                        acceptance_sections: tuple[str, ...] = ()) -> dict[str, object]:
    """Include all resolved blockers conservatively. Never forward free-form review summaries."""
    blockers = [i for i in state.issues if i.finding.tier == "blocking"]
    required = [i for i in blockers if i.status != IssueStatus.RESOLVED]
    clauses = {c.id: c for c in criteria}
    last = state.rounds[-1] if state.rounds else None
    if registered_dispatch(state):
        if (scope.baseline != RepairBaseline(last.input_candidate, last.round)
                or scope.issue_ids != last.issue_ids or set(scope.allowed_files) != set(last.allowed_files)):
            raise SchemaValidationError("Repair input differs from registered round")
    elif scope.baseline.round != len(state.rounds) + 1:
        raise SchemaValidationError("Unexpected repair round")
    if (scope.baseline.candidate != state.candidate or len(clauses) != len(criteria)
            or set(scope.issue_ids) != {i.id for i in required}):
        raise SchemaValidationError("Stale or incomplete repair input")

    def item(issue: Issue) -> dict[str, object]:
        f = issue.finding
        clause = clauses.get(f.criterion)
        if not clause or not all(s.strip() for s in (
            clause.document_hash, clause.text, f.file, f.suggested_fix, f.verification
        )):
            raise SchemaValidationError(f"Incomplete repair evidence: {issue.id}")
        return {"id": issue.id, "finding": asdict(f), "clause": asdict(clause)}

    return {"candidate_id": state.candidate.candidate_id, "baseline": asdict(scope.baseline),
            "goal": goal, "gate_result": gate_result, "allowed_files": scope.allowed_files,
            "approved_scope": [asdict(p) for p in scope.paths],
            "read_only": dict(criteria=[asdict(c) for c in criteria], approvals=approvals,
                              acceptance_sections=acceptance_sections,
                              bindings=[asdict(b) for b in bindings if b.confirmed],
                              known_limitations=known_limitations, commands=commands),
            "must_fix": [item(i) for i in required],
            "must_preserve": [item(i) for i in blockers if i.status == IssueStatus.RESOLVED]
            + [dict(item(i), id=key) for key, i in _issue_index(state, children).items()
               if key.startswith("task/") and i.status == IssueStatus.RESOLVED]}


@dataclass(frozen=True)
class RepairItem:
    id: str
    action: Literal["as_suggested", "alternative", "blocked"]
    reason: str
    files: tuple[str, ...]
    verification: str


@dataclass(frozen=True)
class RepairReceipt:
    baseline: RepairBaseline
    repairs: tuple[RepairItem, ...]


def validate_repair_receipt(raw: str | dict[str, Any], scope: RepairScope) -> RepairReceipt:
    """Bind worker JSON to the dispatch input. Even a valid receipt requires delta check and review."""
    if isinstance(raw, str):
        try:
            raw.encode("utf-8")
            raw = json.loads(raw, object_pairs_hook=_review_object)
        except (ValueError, RecursionError) as exc:
            raise SchemaValidationError("Invalid repair JSON") from exc
    try:
        json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise SchemaValidationError("Invalid repair JSON encoding") from exc
    if (not isinstance(raw, dict) or set(raw) != {"candidate_id", "repairs"}
            or raw["candidate_id"] != scope.baseline.candidate.candidate_id):
        raise SchemaValidationError("Missing or stale repair receipt")
    repairs = []
    for row in _objects(raw["repairs"], "repairs"):
        if set(row) != {"id", "action", "reason", "files", "verification"}:
            raise SchemaValidationError("Invalid repair fields")
        repairs.append(RepairItem(row["id"], row["action"], row["reason"],
                                  tuple(_array(row["files"], "files")), row["verification"]))
    receipt = RepairReceipt(scope.baseline, tuple(repairs))
    _check_declarations(receipt, scope)
    return receipt


def _check_declarations(receipt: RepairReceipt, scope: RepairScope) -> None:
    remaining = set(scope.issue_ids)
    for item in receipt.repairs:
        key = _text(item.id, "id")
        _text(item.reason, "reason")
        _text(item.verification, "verification")
        files = {_path(p, "files") for p in item.files}
        if (key not in remaining or item.action not in ("as_suggested", "alternative", "blocked")
                or len(files) != len(item.files) or (not files and item.action != "blocked")
                or not files <= {p.path for p in scope.paths if p.issue_id == key}):
            raise SchemaValidationError(f"Invalid repair declaration: {key}")
        remaining.remove(key)
    if remaining:
        raise SchemaValidationError(f"Missing repairs: {sorted(remaining)}")


@dataclass(frozen=True)
class ChangeBlock:
    id: str
    content: str  # complete hunk or metadata record
    suspicion: str = ""  # nonempty requires change_checks

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FileDelta:
    path: str
    operation: RepairOperation
    blocks: tuple[ChangeBlock, ...]
    source: str | None = None
    binary: bool = False
    mode_changed: bool = False
    original: str = ""
    revised: str = ""

    @property
    def paths(self) -> tuple[str, ...]:
        return (self.source, self.path) if self.source is not None else (self.path,)


@dataclass(frozen=True)
class DeltaManifest:
    """Trusted Git collector compares baseline.candidate.candidate_sha to candidate, never base_sha."""
    baseline: RepairBaseline
    candidate: Candidate
    files: tuple[FileDelta, ...]
    complete: bool  # includes physical safety, full diff and binary interpretability

    @property
    def suspicious_ids(self) -> tuple[str, ...]:
        return tuple(b.id for f in self.files for b in f.blocks if b.suspicion or f.mode_changed)


@dataclass(frozen=True)
class DeltaCheck:
    associations: tuple[tuple[str, str], ...]  # verified (issue_id, literal path)
    violations: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.violations


def check_repair_delta(scope: RepairScope, manifest: DeltaManifest, changes: RepairReceipt) -> DeltaCheck:
    """Check both directions. No Git, state transitions, billing or issue closure."""
    errors = []
    before, after = scope.baseline.candidate, manifest.candidate
    if (manifest.baseline != scope.baseline or changes.baseline != scope.baseline
            or (after.node, after.cycle) != (before.node, before.cycle)
            or after.candidate_id == before.candidate_id or after.candidate_sha == before.candidate_sha
            or after.tree_sha == before.tree_sha):
        errors.append("Stale candidate or baseline")
    if manifest.complete is not True or not manifest.files:
        errors.append("Incomplete or empty delta")
    try:
        _check_declarations(changes, scope)
    except SchemaValidationError as exc:
        return DeltaCheck((), (*errors, str(exc)))
    declared = {(r.id, path) for r in changes.repairs for path in r.files}
    errors.extend(f"Blocked: {r.id}" for r in changes.repairs if r.action == "blocked")
    allowed = {(p.issue_id, p.path, p.operation) for p in scope.paths}
    matched = set()
    seen = set()
    number = 0
    for f in manifest.files:
        if ((f.operation == "rename") != (f.source is not None) or not f.blocks
                or f.operation not in _OPERATIONS):
            errors.append(f"Invalid file record: {f.path}")
        for b in f.blocks:
            number += 1
            if b.id != f"H{number}" or not b.content:
                errors.append(f"Invalid block H{number}")
        owners = set(scope.issue_ids)
        for path in f.paths:
            if path in seen:
                errors.append(f"Duplicate path: {path}")
            seen.add(path)
            owners &= {i for i, p in declared if p == path and (i, p, f.operation) in allowed}
        if not owners:
            errors.append(f"Unauthorized or undeclared {f.operation}: {f.paths}")
        matched.update((i, p) for i in owners for p in f.paths)
    errors.extend(f"Unmatched declaration: {i} {p}" for i, p in sorted(declared - matched))
    return DeltaCheck(tuple(sorted(matched)), tuple(errors))


def _script_lines(source: str):
    """Hide non-structural braces without moving JavaScript source lines."""
    quote = ""
    for text in source.splitlines():
        code = []
        in_class = False
        i = 0
        while i < len(text):
            ch = text[i]
            i += 1
            if quote == "*/":
                if text.startswith("*/", i - 1):
                    i += 1
                    quote = ""
            elif quote:
                if ch == "\\":
                    i += 1
                elif quote == "/" and ch in "[]":
                    in_class = ch == "["
                elif ch == quote and not in_class:
                    quote = ""
            elif ch in ("'", '"', "`"):
                code.append(" ")
                quote = ch
            elif ch == "/" and text.startswith("/", i):
                break
            elif ch == "/" and text.startswith("*", i):
                code.append(" ")
                quote = "*/"
                i += 1
            elif ch == "/" and re.search(r"(?:^|[=(,:;!?&|{>\[]|\b(?:return|throw|yield|case|await))\s*$",
                                         "".join(code)):
                quote = "/"
                code.append(" ")
            else:
                code.append(ch)
        if quote in ("'", '"', "/"):
            quote = ""
        yield "".join(code)


def _function_map(source: str) -> dict[int, tuple[str, int]]:
    """Innermost Python definition per line, or lexical anchors for other sources."""
    result = {}
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        anchor = None
        owner = ""
        depth = 0
        class_depth = None
        for line, clean in enumerate(_script_lines(source), 1):
            # Keep class names in method identities, including when different
            # components implement handlers with the same name.
            match = re.match(r"\s*(?:(?:export|default|async|public|static|abstract)\s+)*"
                             r"(def|function|class|func|fn|const|let)\s+(\w+)", clean)
            if match and match[1] == "class":
                owner, class_depth = match[2], depth + 1
                anchor = (owner, line)
            elif class_depth is not None and depth == class_depth:
                method = re.match(
                    r"\s*(?:(?:public|private|protected|static|async|override|abstract|get|set|readonly)\s+)*"
                    r"\*?([#$\w]+)\s*(?:<[^>]+>)?\s*(?:\(|=\s*(?:async\s+)?\()", clean)
                # Unknown class members get a separate anchor rather than
                # silently inheriting responsibility from the previous method.
                if method:
                    anchor = (owner + "." + method[1], line)
                elif clean.strip() and not clean.lstrip().startswith(("}", "@")):
                    anchor = (owner + ".<member>", line)
            elif match and class_depth is None:
                anchor = (match[2], line)
            if anchor:
                result[line] = anchor
            depth += clean.count("{") - clean.count("}")
            if class_depth is not None and depth < class_depth and "}" in clean:
                class_depth = anchor = None
                owner = ""
        return result
    pending = [(module, "")]
    while pending:
        node, parent = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parent = f"{parent}.{node.name}" if parent else node.name
            first = min((d.lineno for d in node.decorator_list), default=node.lineno)
            for line in range(first, node.end_lineno + 1):
                result[line] = (parent, node.lineno)
        pending.extend((child, parent) for child in ast.iter_child_nodes(node))
    return result


def _outside_location(block: ChangeBlock, locations: list[Finding], old: dict, new: dict) -> bool:
    header = re.search(r"(?m)^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@.*$", block.content)
    if not header:
        return True
    left, right = int(header[1]), int(header[2])
    targets = {old[f.line] for f in locations if f.line in old}
    symbols = {f.symbol for f in locations if f.symbol and f.line not in old}
    for row in block.content[header.end():].splitlines()[1:]:
        if row.startswith(("-", "+")) and row[1:].strip():
            definition = old.get(left) if row.startswith("-") else new.get(right)
            if definition:
                if (not any(definition[0] == s or definition[0].endswith("." + s) for s in symbols)
                        and definition not in targets
                        and not (row.startswith("+") and any(name == definition[0] for name, _ in targets))):
                    return True
            elif not any(f.line in (left, right) for f in locations):
                return True
        left += row.startswith((" ", "-"))
        right += row.startswith((" ", "+"))
    return False


def repair_artifacts(state: NodeState, delta: DeltaManifest, receipt: RepairReceipt,
                     gates: GateSuite | None, gate_refs: tuple[EvidenceRef, ...], *,
                     candidate_files: Mapping[str, str] | None = None, delivery: tuple[str, ...] = (),
                     ) -> tuple[CandidateEvidence, dict[str, str]]:
    """Keep raw hunks intact. Suspicion requests explanation, never an automatic verdict."""
    artifacts = {}
    refs = []
    suspicious = set(delta.suspicious_ids)

    def add(key: str, kind: Literal["file", "change"], content: str) -> None:
        digest = hashlib.sha256(content.encode()).hexdigest()
        refs.append(EvidenceRef(key, kind, f"{delta.candidate.tree_sha}/{kind}/{digest}"))
        artifacts[key] = content

    records = []
    for file in delta.files:
        owners = [r.id for r in receipt.repairs if file.path in r.files]
        locations = [i.finding for i in state.issues if i.id in owners and i.finding.file in file.paths]
        records.append(dict(path=file.path, source=file.source, operation=file.operation, owners=owners,
                            mode_changed=file.mode_changed, blocks=[b.id for b in file.blocks]))
        old, new = _function_map(file.original), _function_map(file.revised)
        for block in file.blocks:
            add(block.id, "change", block.content)
            removed = [line[1:] for line in block.content.splitlines() if line.startswith("-")
                       and not line.startswith("--- ")]
            if (file.operation == "delete"
                    or any(re.search(r"\b(?:assert\w*|expect|verify|check|test_\w*)\b", line, re.I)
                           for line in removed)
                    or (removed and re.search(r"(^|[/_.-])tests?([/_.-]|$)", file.path, re.I))):
                suspicious.add(block.id)
            if locations and _outside_location(block, locations, old, new):
                suspicious.add(block.id)
    sources = dict(candidate_files or {})
    for file in delta.files:
        if file.revised:
            sources[file.path] = file.revised
    for index, (path, source) in enumerate(sorted(sources.items()), 1):
        add(f"F{index}", "file", json.dumps(dict(path=path, first_line=1, code=source,
                                                tree=delta.candidate.tree_sha), ensure_ascii=False))
    details = dict(receipt=asdict(receipt), files=records, delivery=delivery)
    return CandidateEvidence(delta.candidate, (*refs, *gate_refs), gates, {}, True,
                             tuple(r.id for r in refs if r.id in suspicious), delta.complete, details), artifacts


@dataclass(frozen=True)
class ValidationRound:
    """Same contract for sealed task, milestone, handoff and conflict-resolution commits."""
    candidate: Candidate
    gate_suite_id: str
    commands: tuple[str, ...]

    def __post_init__(self) -> None:
        _text(self.gate_suite_id, "gate_suite_id")
        for command in self.commands:
            _text(command, "command")

    @property
    def commands_digest(self) -> str:
        return hashlib.sha256(json.dumps(self.commands, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CommandReceipt:
    validation: ValidationRound
    ordinal: int  # one-based, also the G number
    total: int
    command: str
    log_key: str
    exit_code: int
    environment_error: bool = False


def validate_gate_suite(validation: ValidationRound, receipts: tuple[CommandReceipt, ...],
                        *, observed: Candidate, clean: bool) -> GateSuite | None:
    """Compare post-run observation with the sealed candidate. None means no mechanical verification."""
    commands = validation.commands
    if observed != validation.candidate or clean is not True or len(receipts) != len(commands):
        raise SchemaValidationError("Changed checkout or incomplete gate suite")
    if not commands:
        return None
    logs = set()
    for n, (cmd, r) in enumerate(zip(commands, receipts), 1):
        _text(r.log_key, "log_key")
        if (r.validation != validation or type(r.ordinal) is not int or r.ordinal != n
                or type(r.total) is not int or r.total != len(commands) or r.command != cmd
                or r.log_key in logs
                or type(r.exit_code) is not int or r.exit_code != 0 or r.environment_error is not False):
            raise SchemaValidationError(f"Invalid or failed gate receipt G{n}")
        logs.add(r.log_key)
    return GateSuite(validation.gate_suite_id, observed, True,
                     tuple(f"G{n}" for n in range(1, len(commands) + 1)))


@dataclass(frozen=True)
class ProgressFacts:
    """Fresh observations at both merge boundaries. Gate evidence comes from validate_gate_suite."""
    candidate: Candidate
    commands: tuple[str, ...]
    gates: GateSuite | None
    open_decisions: tuple[str, ...]
    open_deferrals: tuple[str, ...]
    # Set only after validating the receipt AND delta for this sealed output.
    verified_repair: Candidate | None = None


def require_progress(state: NodeState, path: MergePath, facts: ProgressFacts) -> None:
    task = state.node.node_kind == "task"
    if (not isinstance(path, MergePath) or (path == MergePath.TASK) != task
            or facts.candidate != state.candidate or state.pending or facts.open_decisions):
        raise SchemaValidationError("Wrong candidate, merge path or pending work")
    last = next((r for r in reversed(state.current_rounds) if r.billing_status == "charged"), None)
    if last:
        if last.output_candidate is None:
            raise SchemaValidationError("Repair still in progress")
        if last.issue_ids and (not last.receipt_key or facts.verified_repair != last.output_candidate):
            raise SchemaValidationError("Unverified repair output")
    if path == MergePath.INTERNAL:
        if last and last.output_candidate != state.candidate:
            raise SchemaValidationError("Stale internal repair")
        return  # integrated commit still needs milestone gates and review
    reviews = state.current_reviews
    confirmed = reviews[-1].review.resolved_deferral_ids if reviews and not task else ()
    if state.unresolved or set(facts.open_deferrals) != set(confirmed):
        raise SchemaValidationError("Outstanding issues or deferrals")
    gates = facts.gates
    if (state.gate_suite != gates or bool(facts.commands) != bool(gates)
            or gates and (not gates.passed or len(gates.receipt_ids) != len(facts.commands))):
        raise SchemaValidationError("Missing or changed gate evidence")
    if state.review_required or state.reviews:
        accepted = reviews[-1] if reviews else None
        kinds = (("task", "task_review", "scene_core", "scene_core_review", "task_scope_review")
                 if task else ("milestone", "milestone_review"))
        if accepted and accepted.review.request.review_kind == "task_scope_review":
            previous = reviews[-2] if len(reviews) >= 2 else None
            if (not task or not previous or previous.effective_verdict != VerdictKind.PLAN_AMENDMENT
                    or previous.review.request.candidate != state.candidate or previous.gate_suite != gates
                    or not accepted.review.deferred_items):
                raise SchemaValidationError("Unverified scope deferral")
        if (not accepted or accepted.effective_verdict != VerdictKind.PASS
                or accepted.review.request.candidate != state.candidate or accepted.gate_suite != gates
                or accepted.review.request.review_kind not in kinds
                or accepted.review.request.no_commands != (not facts.commands)):
            raise SchemaValidationError("Missing independent review for this candidate")


def prepare_merge(state: NodeState, facts: ProgressFacts, intent: MergeIntent) -> NodeState:
    require_progress(state, intent.path, facts)
    if state.merge_intent or intent.candidate != state.candidate:
        raise SchemaValidationError("Stale or duplicate merge intent")
    return replace(state, merge_intent=intent, revision=state.revision + 1)


def require_completion(state: NodeState, facts: ProgressFacts, *, intent: MergeIntent,
                       result_sha: str, target_sha: str, target_tree: str) -> None:
    """result_sha must come from the recorded merge, independently of the current target ref."""
    require_progress(state, intent.path, facts)
    if (state.merge_intent != intent or state.candidate != intent.candidate or not result_sha
            or result_sha != target_sha or target_tree != intent.expected_tree):
        raise SchemaValidationError("Merge result does not match intent")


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
