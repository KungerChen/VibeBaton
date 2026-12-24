"""Reusable creation-event and normalized review fixtures."""
from dataclasses import replace
import json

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


def legacy_sample(store, run_id: str) -> str:
    """Select the pre-Phase 32 contract for one stored sample and return its ID.

    Since M7 every real creation route stamps ``repair_contract=1``. A version 1 run only advances
    through engine-produced candidates, reviews, receipts and delivery proofs, so a fixture that
    fabricates task, milestone or run states directly in the store describes a legacy run. Such a
    test keeps covering the legacy contract that historical runs still use (AC22). It must not be
    used to dodge a new-contract assertion.
    """
    with store._connect() as conn:
        rows = conn.execute("SELECT id, payload_json FROM events WHERE run_id=? AND kind='run_created'",
                            (run_id,)).fetchall()
        active = conn.execute("SELECT 1 FROM review_repair_state WHERE run_id=? LIMIT 1", (run_id,)).fetchone()
        if len(rows) != 1 or active or json.loads(rows[0][1]).get("repair_contract") != 1:
            raise AssertionError(f"{run_id} is not a fresh version 1 fixture")
        conn.execute("UPDATE events SET payload_json='{}' WHERE id=?", (rows[0][0],))
    return run_id


def pass_review(prompt: str, summary: str = "Verified") -> str:
    """A scripted first review of the actual version 1 material, including its exact candidate."""
    material = next(json.loads(line) for line in reversed(prompt.splitlines())
                    if line.startswith("{") and '"candidate_id"' in line)
    return json.dumps({
        "target_id": material["target_id"], "candidate_id": material["candidate_id"],
        "verdict": "PASS", "summary": summary, "blocking_issues": [], "issue_checks": [],
        "change_checks": [], "delta_result": "not_applicable", "nitpicks": [],
    })
