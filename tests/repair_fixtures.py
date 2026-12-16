"""Reusable creation-event and normalized review fixtures. No engine or store required."""
from dataclasses import replace

from vibebaton.review_repair import (
    Candidate, EvidenceRef, Finding, GateSuite, IssueCheck, NodeKey, NodeState, Pending,
    Review, ReviewRequest,
)
from vibebaton.schemas import VerdictKind

LEGACY_RUN = {"run_id": "legacy"}
V1_RUN = {"run_id": "v1", "repair_contract": 1}
UNKNOWN_RUN = {"run_id": "future", "repair_contract": 2}
TASK = NodeKey("v1", "task", "M1-T05")


def finding(name: str, line: int) -> Finding:
    return Finding("src/presets.py", "behavior", f"Preset {name} is overwritten", f"AC{line}",
                   f"Preserve preset {name}", f"Run test_preserve_{name}", line=line)


A, B, C = finding("A", 11), finding("B", 12), finding("C", 13)
SUGGESTION = Finding("src/presets.py", "style", "Rename local variable", tier="suggestion")


def candidate(number: int, node: NodeKey = TASK, cycle: int = 0) -> Candidate:
    return Candidate(node, cycle, f"C{number}", "0" * 40, f"{number:040x}", f"{number + 100:040x}")


def awaiting_review(number: int = 1, previous: NodeState | None = None, *, node: NodeKey = TASK) -> NodeState:
    state = previous or NodeState(node, 0, 2, candidate(number, node))
    current = candidate(number, state.node, state.cycle)
    suite = GateSuite(f"S{number}", current, True, (f"G{number}",))
    request = ReviewRequest(
        f"R{number}", current, state.node.node_kind, tuple(issue.id for issue in state.issues),
        (EvidenceRef("H1", "change", f"diff-{number}"), EvidenceRef(f"G{number}", "gate", f"gate-{number}")),
    )
    return replace(state, candidate=current, gate_suite=suite, pending=Pending("review", request))


def initial_review(state: NodeState) -> Review:
    return Review(state.pending.request, "task_reviewer", VerdictKind.MINOR_FIX,
                  "A and B are overwritten", (A, B), artifact_key="review-1")


def followup_review(state: NodeState, findings: tuple[Finding, ...] = (C,)) -> Review:
    return Review(
        state.pending.request, "task_reviewer", VerdictKind.MINOR_FIX, "A fixed, B still overwritten",
        findings, (
            IssueCheck("B001", "resolved", ("H1", "G2"), "H1 preserves A and test_preserve_A passed"),
            IssueCheck("B002", "open", ("H1",), "H1 still replaces B"),
        ), artifact_key="review-2", delta_result="related",
    )
