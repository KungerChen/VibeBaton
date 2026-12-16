"""Versioned, immutable review ledger and its JSON representation."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Any, Literal, Mapping

from .schemas import SchemaValidationError, VerdictKind, _issue_tier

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

    def __post_init__(self) -> None:
        if not self.review_id.strip() or not self.review_kind.strip() or self.correction not in (0, 1):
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


@dataclass(frozen=True)
class AcceptedReview:
    review: Review
    effective_verdict: VerdictKind
    downgrade_reason: str = ""
    gate_suite: GateSuite | None = None


@dataclass(frozen=True)
class Pending:
    kind: Literal["review", "repair", "amendment"]
    request: ReviewRequest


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

    def __post_init__(self) -> None:
        require_contract({"repair_contract": self.repair_contract})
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
        })
        return AcceptedReview(review, VerdictKind(d["effective_verdict"]), d["downgrade_reason"],
                              gate_suite(d.get("gate_suite")))

    data = json.loads(raw)
    require_contract({"repair_contract": data["repair_contract"]})
    data["node"] = NodeKey(**data["node"])
    data["candidate"] = candidate(data["candidate"])
    data["gate_suite"] = gate_suite(data["gate_suite"])
    data["superseded_candidates"] = tuple(map(candidate, data.get("superseded_candidates", ())))
    if (pending := data["pending"]) is not None:
        data["pending"] = Pending(pending["kind"], request(pending["request"]))
    data["issues"] = tuple(Issue(
        i["id"], finding(i["finding"]), IssueStatus(i["status"]),
        tuple(IssueEvent(**{**e, "refs": tuple(e["refs"]), "status": IssueStatus(e["status"])})
              for e in i["history"]),
    ) for i in data["issues"])
    data["reviews"] = tuple(map(accepted, data["reviews"]))
    data["rounds"] = tuple(RepairRound(**{
        **r, "input_candidate": candidate(r["input_candidate"]),
        "output_candidate": candidate(r["output_candidate"]) if r["output_candidate"] else None,
        "attempts": tuple(RepairAttempt(**a) for a in r["attempts"]),
        "issue_ids": tuple(r["issue_ids"]), "allowed_files": tuple(r["allowed_files"]),
        "changed_paths": tuple(r["changed_paths"]),
    }) for r in data["rounds"])
    return NodeState(**data)


@dataclass(frozen=True)
class ReviewDispatch:
    request: ReviewRequest
    gate_suite: GateSuite | None


def queue_review(state: NodeState, dispatch: ReviewDispatch) -> NodeState:
    request = dispatch.request
    if any(a.review.request.review_id == request.review_id for a in state.reviews):
        raise SchemaValidationError("Already accepted review_id")
    pending = state.pending
    if request.correction or (pending and pending.request.review_id == request.review_id):
        if (not pending or pending.kind != "review" or pending.request.correction
                or request != replace(pending.request, correction=1) or dispatch.gate_suite != state.gate_suite):
            raise SchemaValidationError("Correction must preserve the original request and gate suite")
    if state.rounds:
        last = state.rounds[-1]
        if last.billing_status == "charged" and last.output_candidate != request.candidate:
            raise SchemaValidationError("Review does not match repair output")
    history = state.superseded_candidates
    if request.candidate != state.candidate and state.candidate not in history:
        history = (*history, state.candidate)
    return replace(state, candidate=request.candidate, gate_suite=dispatch.gate_suite,
                   superseded_candidates=history,
                   pending=Pending("review", request), revision=state.revision + 1)


def apply_round(state: NodeState, item: RepairRound) -> NodeState:
    """Register before dispatch, then seal or void the same round once."""
    last = state.rounds[-1] if state.rounds else None
    active = last and last.billing_status == "charged" and last.output_candidate is None
    if not active:
        trigger = state.pending.request.review_id if state.pending else None
        if (type(item.round) is not int or item.round != len(state.rounds) + 1
                or item.input_candidate != state.candidate
                or (state.node.node_kind == "task" and state.pending is None and
                    (state.reviews or any(r.billing_status == "charged" for r in state.rounds)))
                or item.trigger_review_id != trigger or (state.pending and state.pending.kind != "repair")
                or item.issue_ids != tuple(i.id for i in state.unresolved)
                or item.billing_status != "charged" or item.output_candidate or item.void_reason
                or item.attempts or item.receipt_key or item.changed_paths or state.repairs_used >= state.repair_limit):
            raise SchemaValidationError("Invalid repair registration or exhausted limit")
        return replace(state, rounds=(*state.rounds, item), repairs_used=state.repairs_used + 1,
                       revision=state.revision + 1)
    if replace(item, attempts=(), changed_paths=(), receipt_key=None, output_candidate=None,
               billing_status="charged", void_reason=None) != last:
        raise SchemaValidationError("Repair does not match registered round")
    if item.billing_status == "voided" and (item.void_reason or "").strip() and not item.output_candidate:
        return replace(state, rounds=(*state.rounds[:-1], item), repairs_used=state.repairs_used - 1,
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
    if (len(required) != len(request.required_issue_ids) or len(checks) != len(review.issue_checks)
            or set(checks) != required or len(reused) != len(request.reused) or required.intersection(reused)
            or required.union(reused) != {issue.id for issue in state.issues}):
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
    for issue in state.issues:
        resolved = issue.status == IssueStatus.RESOLVED
        if issue.id in reused:
            if not resolved or state.node.node_kind == "milestone" or reused[issue.id] not in receipts:
                raise SchemaValidationError(f"Must recheck {issue.id}")
            issues.append(issue)
            continue
        check = checks[issue.id]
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
    return issues


def _merge_issues(state: NodeState, review: Review) -> tuple[Issue, ...]:
    issues = _check_existing(state, review)
    known = {issue.finding.identity: issue.id for issue in issues}
    added = set()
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
            continue  # All original locations remain in AcceptedReview.
        added.add(finding.identity)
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
        issues = _merge_issues(state, review)
        unresolved = [issue.id for issue in issues if issue.status != IssueStatus.RESOLVED]
        if unresolved:
            if effective == VerdictKind.PASS:
                raise SchemaValidationError(f"PASS with unresolved issues: {', '.join(unresolved)}")
            rejects += 1
            pending = Pending("repair", request)
        else:
            if (not state.gate_suite or not state.gate_suite.passed or not review.deferrals_verified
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
    return replace(state, issues=issues, reviews=(*state.reviews, accepted), pending=pending,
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
    }
