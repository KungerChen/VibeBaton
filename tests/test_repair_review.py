"""Scripted v1 review fixtures. No model, database or Git checkout required."""
import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from tests.repair_fixtures import A, B, C, TASK, awaiting_review, initial_review
from vibebaton.review_repair import (
    CandidateEvidence, Coverage, CriterionRef, EvidenceRef, IssueImpact, IssueStatus,
    NodeKey, Pending, Review, ReviewContext, ReviewInvalid, apply_review,
    compatibility_projection, decode_state, select_required_issues, validate_review,
)
from vibebaton.schemas import VerdictKind

TASK_TEMPLATE = Path(__file__).resolve().parents[1] / "src/vibebaton/prompts/repair_v1_task_review.md"
CRITERIA = tuple(CriterionRef(f.criterion, "f" * 64, n, f.suggested_fix)
                 for n, f in enumerate((A, B, C), 11))
COVERAGE = Coverage(CRITERIA[0], "python -m unittest test_preserve_A")


def scripted_context(previous=None, *, number=17, node=TASK, tasks=(), impacts=None,
                     blocks=1, suspicious=("H1",), correction=0):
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
    return ReviewContext(state, request, "task_reviewer", f"raw-{number}", CRITERIA, evidence, impacts or {}, tasks)


def c17_context(**kwargs):
    first = awaiting_review(16)
    return scripted_context(apply_review(first, initial_review(first)), **kwargs)


def golden_review():
    return {
        "target_id": "M1-T05", "candidate_id": "C17", "verdict": "MINOR_FIX",
        "summary": "内置预设已能升级，外部预设仍会被覆盖。",
        "blocking_issues": [], "delta_result": "related",
        "issue_checks": [
            {"id": "B001", "result": "resolved", "refs": ["H1", "G1"],
             "evidence": "H1 保留内置代表型号的解析，内置预设用例通过。"},
            {"id": "B002", "result": "open", "refs": ["H1"],
             "evidence": "H1 的条件没有判断来源，外部副本仍进入升级路径。"},
        ],
        "change_checks": [
            {"id": "H1", "issue_ids": ["B001", "B002"], "result": "related",
             "evidence": "该条件决定两类预设的解析。"}
        ],
        "nitpicks": [],
    }


def initial_pass():
    return dict(golden_review(), verdict="PASS", summary="Both presets preserved", delta_result="not_applicable",
                issue_checks=[], change_checks=[])


class RepairReviewTests(unittest.TestCase):
    def accept(self, raw, ctx):
        review = validate_review(raw, ctx)
        self.assertIsInstance(review, Review)
        result = apply_review(ctx.state, review)
        self.assertEqual(decode_state(json.dumps(asdict(result))), result)
        return result

    def invalid(self, raw, ctx, action="correct"):
        before = asdict(ctx.state)
        error = validate_review(raw, ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, action)
        self.assertEqual(before, asdict(ctx.state))
        return error.error

    def test_golden_review(self):
        ctx = c17_context()
        state = self.accept(json.dumps(golden_review()), ctx)
        self.assertEqual(state.valid_rejects, 2)
        self.assertEqual([i.id for i in state.unresolved], ["B002"])
        self.assertEqual(state.reviews[-1].review.change_checks[0].id, "H1")
        self.assertEqual(compatibility_projection(state)["blocking_issues"][0]["message"], B.message)
        self.assertEqual(ctx.state.valid_rejects, 1)

    def test_required_fields_identity_and_correction(self):
        raw = golden_review()
        ctx = c17_context()
        for key in raw.keys() - {"nitpicks"}:
            with self.subTest(key=key):
                self.invalid({k: v for k, v in raw.items() if k != key}, ctx)
                self.invalid(dict(raw, **{key: {}}), ctx)
        for field, value in (("candidate_id", "C16"), ("target_id", "M1"), ("review_id", "R0"),
                             ("repair_contract", True), ("verdict", "ok"), ("summary", " ")):
            self.invalid(dict(raw, **{field: value}), ctx)
        self.invalid("{broken", ctx)
        self.invalid(json.dumps([raw]), ctx)
        self.invalid(dict(raw, confidence=True), ctx)
        self.invalid("{broken", c17_context(correction=1), "wait")
        self.invalid(raw, replace(ctx, request=replace(ctx.request, review_id="other")), "discard")
        self.accept(raw, c17_context(correction=1))

    def test_checks_history_and_refs(self):
        raw = golden_review()
        ctx = c17_context()
        a, b = raw["issue_checks"]
        for checks in ([a], [a, b, b], [a, dict(b, id="B999")], [a, dict(b, result="reopened")],
                       [a, dict(b, refs=[])], [a, dict(b, refs=["G16"])], [a, dict(b, evidence=" ")]):
            self.invalid(dict(raw, issue_checks=checks), ctx)
        duplicate = dict(asdict(A), related_paths=[], line=42, message="Preset  A is overwritten")
        self.assertIn("B001", self.invalid(dict(raw, blocking_issues=[duplicate]), ctx))
        self.accept(dict(raw, blocking_issues=[dict(duplicate, message="Different failure")]), ctx)
        raw["blocking_issues"] = [{"message": "rename", "tier": "suggestion"}]
        self.assertEqual(self.accept(raw, ctx).reviews[-1].effective_verdict, VerdictKind.MINOR_FIX)
        self.assertIn("B002", self.invalid(dict(raw, verdict="PASS"), ctx))

    def test_new_blockers_tiers_and_amendment(self):
        ctx = scripted_context(blocks=0, suspicious=())
        raw = initial_pass()
        self.accept(raw, ctx)
        reject = dict(raw, verdict="MAJOR_REWORK")
        self.invalid(reject, ctx)
        self.invalid(dict(reject, escalate_reason="upgrade"), ctx)
        for tier in ("suggestion", "known_limitation"):
            item = {"message": "extra", "tier": tier}
            result = self.accept(dict(reject, blocking_issues=[item]), ctx)
            self.assertEqual(result.reviews[-1].effective_verdict, VerdictKind.PASS)
            self.assertTrue(result.reviews[-1].downgrade_reason)
            self.invalid(dict(reject, blocking_issues=[item], escalate_reason="upgrade"), ctx)
        blocker = dict(asdict(A), tier="unknown", related_paths=[{"path": "tests/a.py", "reason": "test"}])
        self.invalid(dict(raw, blocking_issues=[blocker]), ctx)
        for field in ("file", "category", "message", "criterion", "line", "verification", "suggested_fix"):
            self.invalid(dict(reject, blocking_issues=[{k: v for k, v in blocker.items() if k != field}]), ctx)
        for bad in ({"file": "../a"}, {"line": True}, {"related_paths": [{}]}, {"criterion": "AC99"}):
            self.invalid(dict(reject, blocking_issues=[blocker | bad]), ctx)
        del blocker["tier"]
        result = self.accept(dict(reject, blocking_issues=[blocker, blocker, dict(asdict(B), related_paths=[])]), ctx)
        self.assertEqual((len(result.issues), result.valid_rejects), (2, 1))
        amend = dict(target_id=TASK.target_id, candidate_id="C17", verdict="PLAN_AMENDMENT")
        ctx = c17_context()
        self.invalid(amend, ctx)
        amend["summary"] = "Need authorization to change external file format"
        self.assertEqual(self.accept(amend, ctx).issues, ctx.state.issues)
        self.invalid(dict(amend, issue_checks=golden_review()["issue_checks"]), ctx)


    def test_delta_and_original_index(self):
        raw = golden_review()
        ctx = c17_context(blocks=50, suspicious=())
        self.accept(dict(raw, change_checks=[]), ctx)
        ctx = c17_context(blocks=50, suspicious=("H1",))
        h = raw["change_checks"][0]
        for checks in ([], [h, h], [dict(h, id="H51")], [dict(h, issue_ids=[])],
                       [dict(h, evidence="")], [dict(h, result="unrelated")]):
            self.invalid(dict(raw, change_checks=checks), ctx)
        raw.update(delta_result="unrelated", blocking_issues=[
            {"message": "rename", "tier": "suggestion"}, dict(asdict(C), related_paths=[])])
        for index in (0, True, -1, 2):
            self.invalid(dict(raw, change_checks=[dict(h, result="unrelated", new_issue_index=index)]), ctx)
        raw["change_checks"] = [dict(h, result="unrelated", issue_ids=[], new_issue_index=1)]
        self.accept(raw, ctx)
        self.invalid(dict(raw, verdict="PASS"), ctx)

    def test_reuse_requires_matching_coverage_and_no_impact(self):
        state = self.accept(golden_review(), c17_context())
        proof = IssueImpact(False, COVERAGE, "G1")
        def next_context(impact):
            return scripted_context(state, number=18, impacts={"B001": impact, "B002": impact})
        for impact in (IssueImpact(), replace(proof, affected=True), replace(proof, affected=None),
                       replace(proof, receipt_id="G2"), replace(proof, previous=None),
                       replace(proof, previous=replace(COVERAGE, command="different")),
                       replace(proof, previous=replace(COVERAGE, criterion=CRITERIA[1]))):
            self.assertEqual(next_context(impact).request.required_issue_ids, ("B001", "B002"))
        ctx = next_context(proof)
        stale = replace(ctx.evidence, gate_suite=state.gate_suite)
        failed = replace(ctx.evidence, gate_suite=replace(ctx.state.gate_suite, passed=False))
        for evidence in (stale, failed, replace(ctx.evidence, refs=())):
            self.assertEqual(select_required_issues(ctx.state, evidence, ctx.impacts).required_issue_ids,
                             ("B001", "B002"))
        self.assertEqual(ctx.request.reused, (("B001", "G1"),))
        self.assertEqual(ctx.request.required_issue_ids, ("B002",))
        raw = dict(golden_review(), candidate_id="C18", verdict="PASS")
        a, b = raw["issue_checks"]
        b["result"] = "resolved"
        self.accept(dict(raw, issue_checks=[b]), ctx)
        a["result"] = "reopened"
        self.invalid(raw, ctx)
        state = self.accept(dict(raw, verdict="MINOR_FIX"), ctx)
        self.assertEqual(state.issues[0].status, IssueStatus.REOPENED)

    def test_milestone_qualifies_each_task_and_preserves_history(self):
        first = c17_context().state
        other = awaiting_review(node=replace(TASK, target_id="M1-T06"))
        second = apply_review(other, initial_review(other))
        ctx = scripted_context(node=NodeKey(TASK.run_id, "milestone", "M1"), tasks=(first, second),
                               blocks=0, suspicious=())
        ids = ctx.request.required_issue_ids
        self.assertEqual(len(set(ids)), 4)
        checks = [dict(id=k, result="open", refs=["F1"], evidence="Still replaced") for k in ids]
        result = self.accept(dict(initial_pass(), target_id="M1", verdict="MAJOR_REWORK", issue_checks=checks), ctx)
        self.assertEqual(tuple(i.source_id for i in result.issues), ids)
        self.assertEqual(len(first.issues), 2)

    def test_scope_and_milestone_checks_are_independent(self):
        ctx = replace(scripted_context(blocks=0, suspicious=()), scope_review=True)
        item = dict(criterion_ref="AC11", missing_behavior="Integration", suggested_paths=["src/a.py"],
                    verification_hint="test integration")
        raw = dict(initial_pass(), deferred_items=[item])
        self.accept(raw, ctx)
        self.invalid(dict(raw, deferred_items=[{}]), ctx)
        self.invalid(raw, replace(ctx, scope_review=False))
        task = self.accept(golden_review(), c17_context())
        node = NodeKey(TASK.run_id, "milestone", "M1")
        ctx = replace(scripted_context(node=node, tasks=(task,), blocks=0, suspicious=()), deferral_ids=("D1",))
        ids = ctx.request.required_issue_ids
        self.assertEqual(ids, ("task/M1-T05/B001", "task/M1-T05/B002"))
        checks = [dict(id=k, result="resolved", refs=["F1"], evidence="Both paths preserved") for k in ids]
        raw = dict(initial_pass(), target_id="M1", issue_checks=checks, resolved_deferral_ids=["D1"])
        self.accept(raw, ctx)
        self.invalid(dict(raw, issue_checks=checks[:1]), ctx)
        for values in ([], ["D1", "D1"], [ids[0]]):
            self.invalid(dict(raw, resolved_deferral_ids=values), ctx)
        checks[0]["result"] = "reopened"
        raw.update(verdict="MINOR_FIX", resolved_deferral_ids=[])
        linked = self.accept(raw, ctx)
        self.assertEqual(linked.issues[0].source_id, ids[0])
        ctx = scripted_context(linked, number=18, tasks=(task,), blocks=0, suspicious=())
        checks.append(dict(checks[0], id="milestone/M1/B001", result="open"))
        self.assertEqual(len(self.accept(dict(raw, candidate_id="C18"), ctx).issues), 1)

    def test_task_template_contract(self):
        template = TASK_TEMPLATE.read_text(encoding="utf-8")
        for field in (*golden_review(), "required_issue_ids", "new_issue_index", "PLAN_AMENDMENT",
                      "resolved", "reopened", "known_limitation", "repair_contract=1"):
            self.assertIn(field, template)
        self.assertIn("PASS requires all prior issues closed", template)
        self.assertNotIn("_REVIEW_TIER_RULES", template)

