"""Milestone template contract and a valid prefixed milestone review response."""
import copy
import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from tests.repair_fixtures import A, B, C, TASK, awaiting_review, initial_review
from vibebaton.review_repair import (
    CandidateEvidence, Coverage, CriterionRef, EvidenceRef, IssueCheck, IssueStatus,
    NodeKey, Pending, Review, ReviewContext, ReviewInvalid, apply_review,
    compatibility_projection, decode_state, select_required_issues, validate_review,
)
from vibebaton.schemas import VerdictKind

MILESTONE_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "prompts/repair_v1_milestone_review.md"
)
TASK_TEMPLATE = MILESTONE_TEMPLATE.with_name("repair_v1_task_review.md")
MILESTONE = NodeKey(TASK.run_id, "milestone", "M1")
CRITERIA = tuple(CriterionRef(f.criterion, "f" * 64, n, f.suggested_fix)
                 for n, f in enumerate((A, B, C), 11))
COVERAGE = Coverage(CRITERIA[0], "python -m unittest test_preserve_A")


def scripted_context(previous=None, *, number=17, node=TASK, tasks=(), impacts=None,
                     blocks=1, suspicious=("H1",), correction=0, deferral_ids=()):
    state = awaiting_review(number, previous, node=node)
    suite = replace(state.gate_suite, receipt_ids=("G1",))
    refs = tuple(EvidenceRef(f"H{i}", "change", f"C{number}/diff/{i}") for i in range(1, blocks + 1))
    refs += (EvidenceRef("G1", "gate", f"C{number}/gate/1"), EvidenceRef("F1", "file", f"C{number}/src"))
    evidence = CandidateEvidence(state.candidate, refs, suite, {"G1": COVERAGE}, bool(blocks), suspicious)
    state = replace(state, gate_suite=suite)
    selection = select_required_issues(state, evidence, impacts or {}, tasks)
    request = replace(state.pending.request, evidence=refs, required_issue_ids=selection.required_issue_ids,
                      reused=selection.reused, correction=correction)
    state = replace(state, pending=Pending("review", request))
    return ReviewContext(state, request, "milestone_reviewer", f"raw-{number}", CRITERIA, evidence,
                         impacts or {}, tasks, deferral_ids=deferral_ids)


def resolved_task():
    start = awaiting_review(1)
    first = apply_review(start, initial_review(start))
    ctx = scripted_context(first, number=2, node=TASK)
    review = Review(
        ctx.request, "task_reviewer", VerdictKind.PASS, "Both presets preserved",
        issue_checks=(
            IssueCheck("B001", "resolved", ("H1", "G1"), "Preset A remains preserved and G1 passed."),
            IssueCheck("B002", "resolved", ("H1", "G1"), "Preset B remains preserved and G1 passed."),
        ),
        artifact_key="review-2", delta_result="related",
    )
    return apply_review(ctx.state, review)


def milestone_fixture():
    task = resolved_task()
    ctx16 = scripted_context(number=16, node=MILESTONE, tasks=(task,), deferral_ids=("D1",))
    first_raw = {
        "target_id": "M1", "candidate_id": "C16", "verdict": "MINOR_FIX",
        "summary": "Task M1-T05 preset A regressed in the milestone integration.",
        "blocking_issues": [], "delta_result": "related",
        "issue_checks": [
            {"id": "task/M1-T05/B001", "result": "reopened", "refs": ["H1"],
             "evidence": "Milestone integration overwrites preset A again."},
            {"id": "task/M1-T05/B002", "result": "resolved", "refs": ["H1", "G1"],
             "evidence": "Milestone integration preserves preset B."},
        ],
        "change_checks": [
            {"id": "H1", "issue_ids": ["task/M1-T05/B001", "task/M1-T05/B002"],
             "result": "related", "evidence": "H1 changes preset source selection in the milestone integration."}
        ],
        "resolved_deferral_ids": [], "nitpicks": [],
    }
    review = validate_review(json.dumps(first_raw), ctx16)
    assert isinstance(review, Review)
    first = apply_review(ctx16.state, review)
    ctx17 = scripted_context(first, number=17, node=MILESTONE, tasks=(task,), deferral_ids=("D1",))
    return task, first, ctx17


def golden_milestone_review():
    return {
        "target_id": "M1", "candidate_id": "C17",
        "verdict": "PASS",
        "summary": "Milestone integration preserves both presets and closes all tasks and deferral D1.",
        "blocking_issues": [], "delta_result": "related",
        "issue_checks": [
            {"id": "milestone/M1/B001", "result": "resolved", "refs": ["H1", "G1"],
             "evidence": "The linked preset A regression is fixed in C17 and G1 passed."},
            {"id": "task/M1-T05/B001", "result": "resolved", "refs": ["H1", "G1"],
             "evidence": "Task M1-T05 preset A remains fixed in the integrated milestone."},
            {"id": "task/M1-T05/B002", "result": "resolved", "refs": ["H1"],
             "evidence": "Task M1-T05 preset B remains fixed in the integrated milestone."},
        ],
        "change_checks": [
            {"id": "H1", "issue_ids": ["milestone/M1/B001", "task/M1-T05/B001", "task/M1-T05/B002"],
             "result": "related", "evidence": "H1 preserves the preset source distinction in the milestone integration."}
        ],
        "resolved_deferral_ids": ["D1"], "nitpicks": [],
    }


class MilestoneTemplateTests(unittest.TestCase):
    def accept(self, raw, ctx):
        review = validate_review(raw, ctx)
        self.assertIsInstance(review, Review)
        result = apply_review(ctx.state, review)
        self.assertEqual(decode_state(json.dumps(asdict(result))), result)
        return result

    def invalid(self, raw, ctx):
        before = asdict(ctx.state)
        error = validate_review(raw, ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, "correct")
        self.assertEqual(before, asdict(ctx.state))
        return error.error

    def test_template_contract(self):
        template = MILESTONE_TEMPLATE.read_text(encoding="utf-8")
        normalized = " ".join(template.split())
        self.assertTrue(template.startswith("# Milestone review · repair_contract=1\n"))
        self.assertNotEqual(template, TASK_TEMPLATE.read_text(encoding="utf-8"))
        for path in (TASK_TEMPLATE, MILESTONE_TEMPLATE):
            contract = " ".join(path.read_text(encoding="utf-8").split())
            self.assertIn("Each related entry needs nonempty issue_ids", contract)
            self.assertIn("return change_checks: []", contract)
            self.assertIn("Never invent IDs or omit a flagged block", contract)
        for term in (
            *golden_milestone_review().keys(),
            "required_issue_ids", "new_issue_index", "PLAN_AMENDMENT", "resolved",
            "reopened", "known_limitation", "repair_contract=1",
            "Milestone", "complete cumulative milestone delivery", "every subordinate task",
            "including resolved issues", "milestone/M1/B001", "task/M1-T05/B001",
            "linked milestone blocking issue", "reuse the existing linked milestone issue",
            "Do not rewrite or replace task issue history", "resolved_deferral_ids",
            "Keep resolved_deferral_ids independent from issue_checks",
            "complete repair delta", "do not return PASS",
            "PASS requires all prior issues closed", "PLAN_AMENDMENT",
        ):
            self.assertIn(term, normalized)
        self.assertIn("Report newly discovered violations on any round", normalized)
        lower = normalized.lower()
        for forbidden in (
            "_review_tier_rules",
            "if no entry is `blocking`, return `pass`",
            "if there are zero `blocking` issues, you must return",
            "only previously reported defects may be re-raised",
            "on review round 2 and later",
        ):
            self.assertNotIn(forbidden, lower)

    def test_golden_milestone_reply_links_recurring_issue_and_preserves_task_history(self):
        task, first, ctx17 = milestone_fixture()
        task_before = copy.deepcopy(task)
        self.assertEqual(len(first.issues), 1)
        linked = first.issues[0]
        self.assertEqual((linked.id, linked.source_id, linked.status),
                         ("B001", "task/M1-T05/B001", IssueStatus.OPEN))
        self.assertEqual([i.id for i in task.issues], ["B001", "B002"])
        self.assertEqual([len(i.history) for i in task.issues], [2, 2])
        self.assertEqual((first.valid_rejects, first.pending.kind), (1, "repair"))

        self.assertEqual(ctx17.request.required_issue_ids, (
            "milestone/M1/B001", "task/M1-T05/B001", "task/M1-T05/B002",
        ))
        result = self.accept(json.dumps(golden_milestone_review()), ctx17)
        self.assertEqual(task, task_before)
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0].id, "B001")
        self.assertEqual(result.issues[0].source_id, "task/M1-T05/B001")
        self.assertEqual(result.issues[0].history[-1].disposition, "resolved")
        self.assertEqual(result.unresolved, ())
        self.assertIsNone(result.pending)
        self.assertEqual((result.valid_rejects, result.repairs_used), (0, 0))
        projection = compatibility_projection(result)
        self.assertEqual((projection["verdict"], projection["blocking_issues"]), ("PASS", []))
        self.assertEqual(projection["resolved_deferral_ids"], ["D1"])

    def test_milestone_checks_require_every_prefixed_issue_and_exact_deferrals(self):
        _, _, ctx = milestone_fixture()
        raw = golden_milestone_review()
        checks = raw["issue_checks"]
        for index in range(len(checks)):
            with self.subTest(missing=index):
                self.assertIn("Missing issue_checks",
                              self.invalid(dict(raw, issue_checks=checks[:index] + checks[index + 1:]), ctx))
        for bad_id in ("B001", "task/M1-T05/B003", "milestone/M1/B002"):
            with self.subTest(bad_id=bad_id):
                self.invalid(dict(raw, issue_checks=[dict(checks[0], id=bad_id), *checks[1:]]), ctx)
        for check in (
            dict(checks[0], result="open"),
            dict(checks[0], refs=[]),
            dict(checks[0], refs=["G16"]),
            dict(checks[0], evidence=" "),
        ):
            with self.subTest(check=check):
                self.invalid(dict(raw, issue_checks=[check, *checks[1:]]), ctx)
        for deferrals in ([], ["D1", "D1"], ["D1", "D2"], ["task/M1-T05/B001"]):
            with self.subTest(deferrals=deferrals):
                self.invalid(dict(raw, resolved_deferral_ids=deferrals), ctx)
        review = self.accept(raw, ctx)
        self.assertEqual(review.reviews[-1].review.resolved_deferral_ids, ("D1",))

    def test_review_templates_forbid_shell_commands(self):
        for template in (TASK_TEMPLATE, MILESTONE_TEMPLATE):
            with self.subTest(template=template.name):
                text = template.read_text(encoding="utf-8")
                self.assertIn("Do not run shell or terminal commands", text)
                self.assertIn("read-only file tools only", text)


if __name__ == "__main__":
    unittest.main()
