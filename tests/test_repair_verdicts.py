"""Phase 32 valid-verdict and malformed-review matrices across review contexts."""
import json
import unittest
from dataclasses import asdict, replace

from tests.repair_fixtures import A, B, C, TASK, awaiting_review, initial_review
from vibebaton.review_repair import (
    CandidateEvidence, Coverage, CriterionRef, EvidenceRef, IssueImpact, IssueStatus,
    NodeKey, Pending, Review, ReviewContext, ReviewInvalid, apply_review,
    compatibility_projection, decode_state, select_required_issues, validate_review,
)
from vibebaton.schemas import SchemaValidationError, VerdictKind

CRITERIA = tuple(CriterionRef(f.criterion, "f" * 64, n, f.suggested_fix)
                 for n, f in enumerate((A, B, C), 11))
COVERAGE = Coverage(CRITERIA[0], "python -m unittest test_preserve_A")
MILESTONE = NodeKey("v1", "milestone", "M1")


def finding_payload(item, **changes):
    payload = json.loads(json.dumps(asdict(item)))
    payload["related_paths"] = []
    payload.update(changes)
    return payload


def scripted_context(previous=None, *, number=17, node=TASK, tasks=(), impacts=None,
                     blocks=1, suspicious=("H1",), correction=0, review_kind=None,
                     scope_review=False, deferral_ids=(), deferrals_verified=True):
    state = awaiting_review(number, previous, node=node)
    suite = replace(state.gate_suite, receipt_ids=("G1",))
    refs = tuple(EvidenceRef(f"H{i}", "change", f"C{number}/diff/{i}") for i in range(1, blocks + 1))
    refs += (EvidenceRef("G1", "gate", f"C{number}/gate/1"), EvidenceRef("F1", "file", f"C{number}/src"))
    evidence = CandidateEvidence(state.candidate, refs, suite, {"G1": COVERAGE}, bool(blocks), suspicious)
    state = replace(state, gate_suite=suite)
    selection = select_required_issues(state, evidence, impacts or {}, tasks)
    request = replace(state.pending.request, evidence=refs, required_issue_ids=selection.required_issue_ids,
                      reused=selection.reused, correction=correction,
                      review_kind=review_kind or state.node.node_kind)
    state = replace(state, pending=Pending("review", request))
    return ReviewContext(state, request, "task_reviewer", f"raw-{number}", CRITERIA, evidence, impacts or {}, tasks,
                         scope_review=scope_review, deferral_ids=deferral_ids,
                         deferrals_verified=deferrals_verified)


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


def milestone_context(*, resolved=False, **kwargs):
    if resolved:
        task_ctx = c17_context()
        task_review = dict(golden_review(), verdict="PASS", issue_checks=[
            dict(item, result="resolved") for item in golden_review()["issue_checks"]
        ])
        review = validate_review(task_review, task_ctx)
        if not isinstance(review, Review):
            raise AssertionError(review)
        task = apply_review(task_ctx.state, review)
    else:
        task = c17_context().state
    return scripted_context(node=MILESTONE, tasks=(task,), blocks=0, suspicious=(), **kwargs)


def milestone_review(ctx, result="open"):
    return {
        "target_id": "M1", "candidate_id": "C17",
        "verdict": "PASS" if result == "resolved" else "MAJOR_REWORK",
        "summary": "Milestone issues verified" if result == "resolved" else "Milestone still has open issues",
        "blocking_issues": [], "delta_result": "not_applicable",
        "issue_checks": [
            {"id": key, "result": result, "refs": ["G1", "F1"],
             "evidence": f"{key} checked in milestone review"}
            for key in ctx.request.required_issue_ids
        ],
        "change_checks": [], "nitpicks": [],
    }


def review_contexts():
    return tuple((kind, context_for(kind)) for kind in ("task", "scene_core", "scope_review", "milestone"))


def context_for(kind, *, correction=0):
    if kind == "milestone":
        return milestone_context(correction=correction)
    if kind == "task":
        return c17_context(correction=correction)
    if kind == "scene_core":
        return c17_context(review_kind="scene_core_review", correction=correction)
    return c17_context(review_kind="scope_review", scope_review=True, correction=correction)


def pass_context(kind):
    if kind == "milestone":
        return scripted_context(node=MILESTONE, blocks=0, suspicious=(), review_kind="milestone_review")
    if kind == "scene_core":
        return scripted_context(blocks=0, suspicious=(), review_kind="scene_core_review")
    if kind == "scope_review":
        return scripted_context(blocks=0, suspicious=(), review_kind="scope_review", scope_review=True)
    return scripted_context(blocks=0, suspicious=())


def pass_raw(ctx):
    raw = dict(initial_pass(), target_id=ctx.state.node.target_id)
    if ctx.scope_review:
        raw["deferred_items"] = []
    return raw


def baseline(ctx):
    return milestone_review(ctx, "open") if ctx.state.node.node_kind == "milestone" else golden_review()


class RepairVerdictTests(unittest.TestCase):
    def accept(self, raw, ctx):
        before = asdict(ctx.state)
        review = validate_review(raw, ctx)
        self.assertIsInstance(review, Review)
        self.assertEqual(asdict(ctx.state), before)
        result = apply_review(ctx.state, review)
        self.assertEqual(asdict(ctx.state), before)
        self.assertEqual(decode_state(json.dumps(asdict(result))), result)
        return result

    def invalid(self, raw, ctx, action="correct"):
        before = asdict(ctx.state)
        error = validate_review(raw, ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, action)
        self.assertEqual(before, asdict(ctx.state))
        return error.error

    def test_all_contexts_accept_golden_rejection(self):
        for kind, ctx in review_contexts():
            with self.subTest(context=kind):
                raw = baseline(ctx)
                self.assertIsInstance(validate_review(raw, ctx), Review)
                result = self.accept(raw, ctx)
                self.assertEqual(result.valid_rejects, ctx.state.valid_rejects + 1)
                self.assertEqual(result.revision, ctx.state.revision + 1)
                self.assertEqual(len(result.reviews), len(ctx.state.reviews) + 1)
                self.assertEqual(result.pending.kind, "repair")
                accepted = result.reviews[-1]
                expected_verdict = VerdictKind.MAJOR_REWORK if kind == "milestone" else VerdictKind.MINOR_FIX
                self.assertEqual(accepted.effective_verdict, expected_verdict)
                self.assertEqual(accepted.review.request.review_id, ctx.request.review_id)
                if kind == "milestone":
                    self.assertEqual([i.id for i in result.unresolved], ["B001", "B002"])
                    self.assertEqual([i.source_id for i in result.issues],
                                     ["task/M1-T05/B001", "task/M1-T05/B002"])
                else:
                    self.assertEqual([(i.id, i.status) for i in result.issues],
                                     [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.OPEN)])
                    projection = compatibility_projection(result)
                    self.assertEqual(projection["verdict"], "MINOR_FIX")
                    self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B002"])
                    self.assertIsNone(projection["downgraded_from"])
                self.assertIs(apply_review(result, validate_review(raw, ctx)), result)

    def test_ac02_valid_verdict_matrix_across_contexts(self):
        for kind in ("task", "scene_core", "scope_review", "milestone"):
            ctx = pass_context(kind)
            raw = pass_raw(ctx)
            with self.subTest(context=kind, verdict="PASS"):
                result = self.accept(raw, ctx)
                self.assertEqual((result.issues, result.valid_rejects, result.pending), ((), 0, None))
                self.assertEqual(result.reviews[-1].effective_verdict, VerdictKind.PASS)
                self.assertEqual(compatibility_projection(result)["verdict"], "PASS")
            with self.subTest(context=kind, verdict="blocking"):
                blocked = dict(raw, verdict="MAJOR_REWORK", blocking_issues=[finding_payload(C)])
                result = self.accept(blocked, ctx)
                self.assertEqual(([i.id for i in result.issues], result.valid_rejects), (["B001"], 1))
                self.assertEqual(result.issues[0].finding, C)
                self.assertEqual(result.pending.kind, "repair")
                self.assertEqual(result.reviews[-1].effective_verdict, VerdictKind.MAJOR_REWORK)
                self.assertEqual(compatibility_projection(result)["verdict"], "MAJOR_REWORK")
            with self.subTest(context=kind, verdict="multiple blockers"):
                second = finding_payload(C, message="Second regression", line=14)
                blocked = dict(raw, verdict="MINOR_FIX", blocking_issues=[finding_payload(C), second])
                result = self.accept(blocked, ctx)
                self.assertEqual([i.id for i in result.issues], ["B001", "B002"])
                self.assertEqual(result.valid_rejects, 1)
                self.assertEqual(result.pending.kind, "repair")
            with self.subTest(context=kind, verdict="suggestion"):
                suggested = dict(raw, verdict="MINOR_FIX",
                                 blocking_issues=[{"message": "rename", "tier": "suggestion"}])
                result = self.accept(suggested, ctx)
                self.assertEqual((result.issues, result.valid_rejects, result.pending), ((), 0, None))
                accepted = result.reviews[-1]
                self.assertEqual(accepted.effective_verdict, VerdictKind.PASS)
                self.assertTrue(accepted.downgrade_reason)
                projection = compatibility_projection(result)
                self.assertEqual((projection["verdict"], projection["downgraded_from"], projection["nitpicks"]),
                                 ("PASS", "MINOR_FIX", ["rename"]))
            with self.subTest(context=kind, verdict="known limitation"):
                known = dict(raw, verdict="MAJOR_REWORK", blocking_issues=[
                    {"message": "External preset directory is read-only", "tier": "known_limitation"}])
                result = self.accept(known, ctx)
                self.assertEqual((result.issues, result.valid_rejects, result.pending), ((), 0, None))
                accepted = result.reviews[-1]
                self.assertEqual(accepted.effective_verdict, VerdictKind.PASS)
                self.assertTrue(accepted.downgrade_reason)
                projection = compatibility_projection(result)
                self.assertEqual(projection["verdict"], "PASS")
                self.assertEqual([item["message"] for item in projection["known_limitations"]],
                                 ["External preset directory is read-only"])
                self.assertEqual(projection["nitpicks"], [])
            with self.subTest(context=kind, verdict="unknown tier"):
                unknown = dict(raw, verdict="MINOR_FIX", blocking_issues=[finding_payload(C, tier="unknown")])
                result = self.accept(unknown, ctx)
                self.assertEqual(result.issues[0].id, "B001")
                self.assertEqual(result.issues[0].finding.tier, "blocking")
                self.assertEqual(result.valid_rejects, 1)
                self.assertEqual(result.pending.kind, "repair")
                self.assertEqual(compatibility_projection(result)["blocking_issues"][0]["id"], "B001")
            with self.subTest(context=kind, verdict="escalation only"):
                for case in (
                    dict(raw, verdict="MINOR_FIX", blocking_issues=[], escalate_reason="upgrade"),
                    dict(raw, verdict="MAJOR_REWORK",
                         blocking_issues=[{"message": "rename", "tier": "suggestion"}],
                         escalate_reason="upgrade"),
                ):
                    error = self.invalid(case, ctx)
                    self.assertIn("Rejection without actionable issues", error)
            with self.subTest(context=kind, verdict="empty rejection"):
                for verdict in ("MINOR_FIX", "MAJOR_REWORK"):
                    error = self.invalid(dict(raw, verdict=verdict, blocking_issues=[]), ctx)
                    self.assertIn("Rejection without actionable issues", error)
            with self.subTest(context=kind, verdict="PASS with blocker"):
                error = self.invalid(dict(raw, blocking_issues=[finding_payload(C)]), ctx)
                self.assertIn("PASS with unresolved issues", error)
                self.assertIn("B001", error)
        for kind in ("task", "scene_core", "scope_review", "milestone"):
            with self.subTest(context=kind, verdict="old issue open yet PASS"):
                ctx = context_for(kind)
                raw = baseline(ctx)
                error = self.invalid(dict(raw, verdict="PASS"), ctx)
                self.assertIn("PASS with unresolved issues", error)
                self.assertIn("B002" if kind != "milestone" else "B001", error)

    def test_ac03_malformed_matrix_across_contexts(self):
        for kind, ctx in review_contexts():
            raw = baseline(ctx)
            checks = raw["issue_checks"]
            first, second = checks
            with self.subTest(context=kind, case="baseline"):
                self.assertIsInstance(validate_review(raw, ctx), Review)
            with self.subTest(context=kind, case="corrupt JSON"):
                body = json.dumps(raw)
                self.assertIsInstance(validate_review(f"```json\n{body}\n```", ctx), Review)
                for damaged in ("{broken", json.dumps([raw]), "null", "",
                                f"```json\n[{body}]\n```", '```json\n{"outer":' + body + '\n```'):
                    self.invalid(damaged, ctx)
            with self.subTest(context=kind, case="missing and wrong-typed fields"):
                for key in raw.keys() - {"nitpicks"}:
                    self.invalid({k: v for k, v in raw.items() if k != key}, ctx)
                    self.invalid(dict(raw, **{key: {}}), ctx)
                self.invalid(dict(raw, nitpicks={}), ctx)
            with self.subTest(context=kind, case="identity and contract"):
                for value in (None, "", "wrong", "M1-T06"):
                    self.invalid(dict(raw, target_id=value), ctx)
                for value in (None, "", "wrong", "C16", "C18"):
                    self.invalid(dict(raw, candidate_id=value), ctx)
                for value in (None, "", "R0", "R16"):
                    self.invalid(dict(raw, review_id=value), ctx)
                self.assertIsInstance(
                    validate_review(dict(raw, review_id=ctx.request.review_id), ctx), Review)
                for value in (True, False, 0, 2, 1.0, "1", None, {}):
                    self.invalid(dict(raw, repair_contract=value), ctx)
                self.assertIsInstance(validate_review(dict(raw, repair_contract=1), ctx), Review)
                for value in ("ok", "minor_fix", " PASS", "", None, 17):
                    self.invalid(dict(raw, verdict=value), ctx)
                for value in ("", " ", "\n\t", None, 17):
                    self.invalid(dict(raw, summary=value), ctx)
                for value in (True, False, "nan", "inf", None, {}):
                    self.invalid(dict(raw, confidence=value), ctx)
                self.assertIsInstance(validate_review(dict(raw, confidence=0.9), ctx), Review)
            with self.subTest(context=kind, case="duplicate and unknown issue IDs"):
                self.invalid(dict(raw, issue_checks=[first, second, second]), ctx)
                self.invalid(dict(raw, issue_checks=[first, dict(second, id=first["id"])]), ctx)
                self.invalid(dict(raw, issue_checks=[first, dict(second, id="B999")]), ctx)
                self.invalid(dict(raw, issue_checks=[*checks, dict(first, id="B999")]), ctx)
            with self.subTest(context=kind, case="duplicate and unknown change blocks"):
                if raw.get("change_checks"):
                    h = raw["change_checks"][0]
                    self.invalid(dict(raw, change_checks=[h, h]), ctx)
                    self.invalid(dict(raw, change_checks=[dict(h, id="H99")]), ctx)
                    self.invalid(dict(raw, change_checks=[dict(h, issue_ids=[])]), ctx)
                    self.invalid(dict(raw, change_checks=[
                        dict(h, issue_ids=[h["issue_ids"][0], h["issue_ids"][0]])]), ctx)
                    self.invalid(dict(raw, change_checks=[dict(h, issue_ids=["B999"])]), ctx)
                else:
                    added = {"id": "H1", "issue_ids": [first["id"]], "result": "related", "evidence": "extra"}
                    self.invalid(dict(raw, change_checks=[added]), ctx)
            with self.subTest(context=kind, case="missing required issue checks"):
                error = self.invalid(dict(raw, issue_checks=checks[:1]), ctx)
                self.assertIn("Missing issue_checks", error)
                self.assertIn(second["id"], error)
                error = self.invalid(dict(raw, issue_checks=[]), ctx)
                self.assertIn(first["id"], error)
                self.assertIn(second["id"], error)
            with self.subTest(context=kind, case="issue check refs and evidence"):
                for target in (first, second):
                    with self.subTest(check=target["id"]):
                        def mutate(**changes):
                            return [dict(item, **changes) if item["id"] == target["id"] else item
                                    for item in checks]

                        self.invalid(dict(raw, issue_checks=mutate(refs=[])), ctx)
                        error = self.invalid(dict(raw, issue_checks=mutate(refs=["G16"])), ctx)
                        self.assertIn("Invalid refs", error)
                        self.assertIn(target["id"], error)
                        duplicate_ref = target["refs"][0]
                        error = self.invalid(dict(raw, issue_checks=mutate(refs=[duplicate_ref, duplicate_ref])), ctx)
                        self.assertIn("Duplicate", error)
                        self.invalid(dict(raw, issue_checks=mutate(refs="H1")), ctx)
                        self.invalid(dict(raw, issue_checks=mutate(evidence=" ")), ctx)
                        self.invalid(dict(raw, issue_checks=mutate(evidence="")), ctx)
                        self.invalid(dict(raw, issue_checks=mutate(evidence=3)), ctx)
                        missing_ref = [{k: v for k, v in item.items() if k != "refs"}
                                       if item["id"] == target["id"] else item for item in checks]
                        self.invalid(dict(raw, issue_checks=missing_ref), ctx)
                        missing_evidence = [{k: v for k, v in item.items() if k != "evidence"}
                                            if item["id"] == target["id"] else item for item in checks]
                        self.invalid(dict(raw, issue_checks=missing_evidence), ctx)

    def test_ac03_correction_accepts_once_and_waits_on_second_error(self):
        for kind in ("task", "scene_core", "scope_review", "milestone"):
            with self.subTest(context=kind):
                first_ctx = context_for(kind)
                raw = baseline(first_ctx)
                self.invalid(dict(raw, target_id="wrong"), first_ctx, "correct")
                corrected_ctx = context_for(kind, correction=1)
                before = asdict(corrected_ctx.state)
                self.invalid("{broken", corrected_ctx, "wait")
                self.invalid(dict(raw, issue_checks=[]), corrected_ctx, "wait")
                self.assertEqual(asdict(corrected_ctx.state), before)
                self.assertEqual(corrected_ctx.state.valid_rejects, before["valid_rejects"])
                self.assertEqual(corrected_ctx.state.rounds, ())
                result = self.accept(raw, corrected_ctx)
                self.assertEqual(result.valid_rejects, corrected_ctx.state.valid_rejects + 1)
                self.assertEqual(result.revision, corrected_ctx.state.revision + 1)
                self.assertEqual(result.reviews[-1].review.request.correction, 1)
                self.assertEqual(sum(r.review.request.review_id == corrected_ctx.request.review_id
                                     for r in result.reviews), 1)
                snapshot = asdict(result)
                self.assertIs(apply_review(result, validate_review(raw, corrected_ctx)), result)
                self.assertEqual(asdict(result), snapshot)

    def test_finding_fields_and_tier_matrix_across_contexts(self):
        for kind in ("task", "scene_core", "scope_review", "milestone"):
            ctx = pass_context(kind)
            blocker = finding_payload(A)
            base = dict(pass_raw(ctx), verdict="MINOR_FIX", blocking_issues=[blocker])
            with self.subTest(context=kind, case="complete blocker"):
                result = self.accept(base, ctx)
                self.assertEqual([i.id for i in result.issues], ["B001"])
                self.assertEqual(result.issues[0].finding, A)
                self.assertEqual(result.valid_rejects, 1)
            for field in ("file", "category", "message", "criterion", "line", "verification", "suggested_fix"):
                with self.subTest(context=kind, missing=field):
                    payload = {k: v for k, v in blocker.items() if k != field}
                    self.invalid(dict(base, blocking_issues=[payload]), ctx)
            with self.subTest(context=kind, case="optional blocker fields"):
                for key in ("tier", "symbol", "related_paths"):
                    payload = {k: v for k, v in blocker.items() if k != key}
                    result = self.accept(dict(base, blocking_issues=[payload]), ctx)
                    self.assertEqual(result.issues[0].finding.tier, "blocking")
            with self.subTest(context=kind, case="symbol instead of line"):
                payload = {k: v for k, v in blocker.items() if k != "line"}
                payload["symbol"] = "PresetRegistry.apply"
                result = self.accept(dict(base, blocking_issues=[payload]), ctx)
                self.assertIsNone(result.issues[0].finding.line)
                self.assertEqual(result.issues[0].finding.symbol, "PresetRegistry.apply")
            with self.subTest(context=kind, case="invalid blocker values"):
                for change in (
                    {"file": "../a"}, {"file": "src\\presets.py"}, {"line": True}, {"line": 0},
                    {"line": None}, {"criterion": "AC99"}, {"symbol": 5}, {"id": "B999"},
                    {"message": " "}, {"related_paths": [{}]},
                    {"related_paths": [{"path": "../a", "reason": "test"}]},
                    {"related_paths": "src/a.py"},
                ):
                    self.invalid(dict(base, blocking_issues=[dict(blocker, **change)]), ctx)
                valid = dict(blocker, related_paths=[{"path": "src/a.py", "reason": "related"}])
                result = self.accept(dict(base, blocking_issues=[valid]), ctx)
                self.assertEqual(result.issues[0].finding.related_paths[0].path, "src/a.py")

    def test_ac15_complete_delta_and_change_checks(self):
        ctx = c17_context(blocks=50, suspicious=())
        self.assertEqual([ref.id for ref in ctx.evidence.refs if ref.kind == "change"],
                         [f"H{i}" for i in range(1, 51)])
        accepted = self.accept(dict(golden_review(), change_checks=[]), ctx)
        self.assertEqual(accepted.reviews[-1].review.change_checks, ())
        self.assertEqual(accepted.reviews[-1].review.delta_result, "related")
        self.assertIsInstance(validate_review(golden_review(), ctx), Review)
        flagged = c17_context(blocks=50, suspicious=("H37",))
        h37 = {"id": "H37", "issue_ids": ["B001", "B002"], "result": "related", "evidence": "H37 is necessary"}
        self.assertIsInstance(validate_review(dict(golden_review(), change_checks=[h37]), flagged), Review)
        error = self.invalid(dict(golden_review(), change_checks=[]), flagged)
        self.assertIn("Missing change_checks", error)
        self.assertIn("H37", error)
        self.invalid(dict(golden_review(), change_checks=[dict(h37, id="H99")]), flagged)
        self.assertEqual(self.accept(dict(golden_review(), change_checks=[h37]), flagged)
                         .reviews[-1].review.change_checks[0].id, "H37")

        delta_ctx = c17_context(blocks=2, suspicious=("H1",))
        base = golden_review()
        h = base["change_checks"][0]
        unrelated = dict(h, result="unrelated", issue_ids=["B002"])
        error = self.invalid(dict(base, change_checks=[unrelated]), delta_ctx)
        self.assertIn("delta_result contradicts change_checks", error)
        error = self.invalid(dict(base, delta_result="unrelated", change_checks=[dict(h, result="related")]), delta_ctx)
        self.assertIn("delta_result contradicts change_checks", error)
        error = self.invalid(dict(base, delta_result="unrelated",
                                  change_checks=[dict(h, result="unrelated", issue_ids=["B001"])]), delta_ctx)
        self.assertIn("Unrelated change H1 requires an unresolved issue", error)
        rejected_delta = self.accept(dict(base, delta_result="unrelated", change_checks=[unrelated]), delta_ctx)
        self.assertEqual(rejected_delta.reviews[-1].review.delta_result, "unrelated")
        self.assertEqual(rejected_delta.reviews[-1].effective_verdict, VerdictKind.MINOR_FIX)
        self.assertEqual(rejected_delta.valid_rejects, delta_ctx.state.valid_rejects + 1)
        self.assertEqual(rejected_delta.pending.kind, "repair")
        self.assertEqual([i.id for i in rejected_delta.unresolved], ["B002"])
        error = self.invalid(dict(base, delta_result="unrelated", change_checks=[unrelated], verdict="PASS"),
                             delta_ctx)
        self.assertIn("PASS with unresolved issues", error)

        indexed = dict(
            base, verdict="MINOR_FIX", delta_result="unrelated",
            blocking_issues=[{"message": "rename", "tier": "suggestion"}, finding_payload(C)],
            issue_checks=[dict(base["issue_checks"][0], result="resolved"),
                          dict(base["issue_checks"][1], result="resolved")],
            change_checks=[],
        )
        indexed_change = dict(h, result="unrelated", issue_ids=[])
        for index in (0, True, -1, 2):
            error = self.invalid(dict(indexed, change_checks=[dict(indexed_change, new_issue_index=index)]),
                                 delta_ctx)
            self.assertIn("new_issue_index", error)
        fixed = self.accept(dict(indexed, change_checks=[dict(indexed_change, new_issue_index=1)]), delta_ctx)
        self.assertEqual([(i.id, i.status) for i in fixed.issues],
                         [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.RESOLVED),
                          ("B003", IssueStatus.OPEN)])
        self.assertEqual(fixed.valid_rejects, delta_ctx.state.valid_rejects + 1)
        self.assertEqual(fixed.reviews[-1].review.change_checks[0].new_issue_index, 1)

    def test_ac34_unresolved_old_issue_survives_suggestion_and_empty_blockers(self):
        for label, findings, nitpicks in (
            ("empty new blockers", [], []),
            ("suggestion", [{"message": "rename", "tier": "suggestion"}], ["rename"]),
            ("known limitation", [{"message": "External dir unavailable", "tier": "known_limitation"}], []),
        ):
            with self.subTest(case=label):
                ctx = c17_context()
                raw = dict(golden_review(), blocking_issues=findings)
                result = self.accept(raw, ctx)
                self.assertEqual((result.valid_rejects, result.pending.kind), (2, "repair"))
                self.assertEqual([i.id for i in result.unresolved], ["B002"])
                self.assertEqual([i.status for i in result.issues],
                                 [IssueStatus.RESOLVED, IssueStatus.OPEN])
                accepted = result.reviews[-1]
                self.assertEqual((accepted.review.verdict, accepted.effective_verdict, accepted.downgrade_reason),
                                 (VerdictKind.MINOR_FIX, VerdictKind.MINOR_FIX, ""))
                projection = compatibility_projection(result)
                self.assertEqual(projection["verdict"], "MINOR_FIX")
                self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B002"])
                self.assertEqual([item["message"] for item in projection["blocking_issues"]], [B.message])
                self.assertEqual(projection["nitpicks"], nitpicks)
                error = self.invalid(dict(raw, verdict="PASS"), ctx)
                self.assertIn("PASS with unresolved issues", error)
                self.assertIn("B002", error)
                self.assertIs(apply_review(result, validate_review(raw, ctx)), result)

    def test_ac34_reuse_requires_matching_current_coverage(self):
        base_state = self.accept(golden_review(), c17_context())
        self.assertEqual(base_state.valid_rejects, 2)
        self.assertEqual([i.status for i in base_state.issues],
                         [IssueStatus.RESOLVED, IssueStatus.OPEN])
        proof = IssueImpact(False, COVERAGE, "G1")
        next_ctx = scripted_context(base_state, number=18, impacts={"B001": proof, "B002": proof})
        self.assertEqual(next_ctx.request.reused, (("B001", "G1"),))
        self.assertEqual(next_ctx.request.required_issue_ids, ("B002",))
        a, b = golden_review()["issue_checks"]
        passed = self.accept(
            dict(golden_review(), candidate_id="C18", verdict="PASS",
                 issue_checks=[dict(b, result="resolved")]),
            next_ctx,
        )
        self.assertEqual(passed.valid_rejects, 0)
        self.assertEqual([i.status for i in passed.issues],
                         [IssueStatus.RESOLVED, IssueStatus.RESOLVED])
        self.assertIsNone(passed.pending)
        self.assertEqual([c.id for c in passed.reviews[-1].review.issue_checks], ["B002"])
        self.assertEqual(passed.issues[0].last_review_id, base_state.issues[0].last_review_id)
        self.assertEqual(passed.issues[1].last_review_id, "R18")
        self.assertEqual(passed.reviews[-1].effective_verdict, VerdictKind.PASS)

        reopened = self.accept(
            dict(golden_review(), candidate_id="C18", verdict="MINOR_FIX",
                 issue_checks=[dict(a, result="reopened"), b]),
            next_ctx,
        )
        self.assertEqual(reopened.issues[0].status, IssueStatus.REOPENED)
        self.assertEqual(reopened.issues[0].history[-1].disposition, "regression")
        self.assertEqual([i.id for i in reopened.unresolved], ["B001", "B002"])
        self.assertEqual(reopened.valid_rejects, 3)

        raw_pass = dict(golden_review(), candidate_id="C18", verdict="PASS")
        differs = (
            IssueImpact(),
            replace(proof, affected=True),
            replace(proof, affected=None),
            replace(proof, receipt_id="G2"),
            replace(proof, previous=None),
            replace(proof, previous=replace(COVERAGE, command="different")),
            replace(proof, previous=replace(COVERAGE, criterion=CRITERIA[1])),
            replace(proof, previous=replace(COVERAGE, criterion=replace(CRITERIA[0], document_hash=" "))),
            replace(proof, previous=replace(COVERAGE, criterion=replace(CRITERIA[0], text=" "))),
        )
        for impact in differs:
            with self.subTest(impact=impact):
                required_ctx = scripted_context(base_state, number=18, impacts={"B001": impact, "B002": proof})
                self.assertEqual(required_ctx.request.required_issue_ids, ("B001", "B002"))
                self.assertEqual(required_ctx.request.reused, ())
                error = self.invalid(dict(raw_pass, issue_checks=[dict(b, result="resolved")]), required_ctx)
                self.assertIn("Missing issue_checks", error)
                self.assertIn("B001", error)
        stale = replace(next_ctx.evidence, gate_suite=base_state.gate_suite)
        failed = replace(next_ctx.evidence, gate_suite=replace(next_ctx.state.gate_suite, passed=False))
        for evidence in (stale, failed, replace(next_ctx.evidence, refs=()),
                         replace(next_ctx.evidence, bindings={})):
            with self.subTest(evidence=evidence):
                self.assertEqual(
                    select_required_issues(next_ctx.state, evidence, next_ctx.impacts).required_issue_ids,
                    ("B001", "B002"),
                )

    def test_scope_review_and_milestone_deferral_matrix(self):
        item = {"criterion_ref": "AC11", "missing_behavior": "Integration",
                "suggested_paths": ["src/a.py"], "verification_hint": "test integration"}
        ctx = scripted_context(blocks=0, suspicious=(), review_kind="scope_review", scope_review=True)
        result = self.accept(dict(initial_pass(), deferred_items=[]), ctx)
        self.assertEqual((compatibility_projection(result)["deferred_items"], result.pending), ([], None))
        error = self.invalid(initial_pass(), ctx)
        self.assertIn("Missing deferred_items", error)
        with self.subTest(case="valid deferred item"):
            valid = dict(initial_pass(), deferred_items=[item])
            result = self.accept(valid, ctx)
            self.assertEqual([d.to_dict() for d in result.reviews[-1].review.deferred_items], [item])
            self.assertEqual(compatibility_projection(result)["deferred_items"], [item])
        with self.subTest(case="invalid deferred items"):
            for key in item:
                self.invalid(dict(initial_pass(), deferred_items=[{k: v for k, v in item.items() if k != key}]), ctx)
            for key in ("criterion_ref", "missing_behavior", "verification_hint"):
                self.invalid(dict(initial_pass(), deferred_items=[dict(item, **{key: " "})]), ctx)
            for bad in ({"suggested_paths": "src/a.py"}, {"suggested_paths": [""]},
                        {"suggested_paths": ["../a.py"]}, {"suggested_paths": ["src\\a.py"]},
                        {"suggested_paths": [1]}, {"criterion_ref": "AC99"}):
                self.invalid(dict(initial_pass(), deferred_items=[item | bad]), ctx)
        task_ctx = scripted_context(blocks=0, suspicious=())
        self.invalid(dict(initial_pass(), deferred_items=[item]), task_ctx)
        milestone_ctx = scripted_context(node=MILESTONE, blocks=0, suspicious=(), scope_review=True,
                                         review_kind="milestone_review")
        self.invalid(dict(initial_pass(), target_id="M1", deferred_items=[item]), milestone_ctx)

    def test_milestone_deferrals_require_confirmation(self):
        ctx = scripted_context(node=MILESTONE, blocks=0, suspicious=(), deferral_ids=("D1",),
                               review_kind="milestone_review")
        raw = dict(initial_pass(), target_id="M1", resolved_deferral_ids=["D1"])
        result = self.accept(raw, ctx)
        accepted = result.reviews[-1]
        self.assertEqual(accepted.review.resolved_deferral_ids, ("D1",))
        self.assertEqual(accepted.review.request, ctx.request)
        self.assertTrue(accepted.review.deferrals_verified)
        self.assertEqual(compatibility_projection(result)["resolved_deferral_ids"], ["D1"])
        self.assertEqual(result.valid_rejects, 0)
        self.assertIsNone(result.pending)
        task_ctx = scripted_context(blocks=0, suspicious=(), deferral_ids=("D1",))
        for label, bad, candidate_ctx in (
            ("missing confirmation", dict(initial_pass(), target_id="M1"), ctx),
            ("duplicate confirmation", dict(raw, resolved_deferral_ids=["D1", "D1"]), ctx),
            ("unknown confirmation", dict(raw, resolved_deferral_ids=["D2"]), ctx),
            ("unverified deferral", raw, replace(ctx, deferrals_verified=False)),
            ("task deferral", dict(initial_pass(), resolved_deferral_ids=["D1"]), task_ctx),
        ):
            with self.subTest(case=label):
                self.invalid(bad, candidate_ctx)
        empty_ctx = scripted_context(node=MILESTONE, blocks=0, suspicious=(), review_kind="milestone_review")
        self.invalid(dict(initial_pass(), target_id="M1", resolved_deferral_ids=["D1"]), empty_ctx)

    def test_plan_amendment_preserves_decisions_and_scope(self):
        task = c17_context().state
        base_ctx = milestone_context()
        base_review = validate_review(milestone_review(base_ctx, "open"), base_ctx)
        self.assertIsInstance(base_review, Review)
        accepted_milestone = apply_review(base_ctx.state, base_review)
        milestone_ctx = scripted_context(accepted_milestone, number=18, node=MILESTONE, tasks=(task,),
                                         blocks=0, suspicious=(), review_kind="milestone_review")
        contexts = (
            ("task", c17_context()),
            ("scene_core", c17_context(review_kind="scene_core_review")),
            ("scope_review", c17_context(review_kind="scope_review", scope_review=True)),
            ("milestone", milestone_ctx),
        )
        fields = ("blocking_issues", "issue_checks", "change_checks", "resolved_deferral_ids", "deferred_items")
        for kind, ctx in contexts:
            amend = {"target_id": ctx.state.node.target_id,
                     "candidate_id": ctx.state.candidate.candidate_id,
                     "verdict": "PLAN_AMENDMENT",
                     "summary": "Need authorization to change the reviewed scope"}
            with self.subTest(context=kind, case="preserves"):
                result = self.accept(amend, ctx)
                self.assertEqual(result.issues, ctx.state.issues)
                self.assertEqual(result.valid_rejects, ctx.state.valid_rejects)
                self.assertEqual(result.pending.kind, "amendment")
                self.assertEqual(result.pending.request, ctx.request)
                self.assertEqual(result.reviews[:-1], ctx.state.reviews)
                accepted = result.reviews[-1]
                self.assertEqual((accepted.review.verdict, accepted.effective_verdict, accepted.downgrade_reason),
                                 (VerdictKind.PLAN_AMENDMENT, VerdictKind.PLAN_AMENDMENT, ""))
                projection = compatibility_projection(result)
                self.assertEqual(projection["verdict"], "PLAN_AMENDMENT")
                self.assertIsNone(projection["downgraded_from"])
            with self.subTest(context=kind, case="empty arrays allowed"):
                result = self.accept(dict(amend, **{field: [] for field in fields}), ctx)
                self.assertEqual(result.pending.kind, "amendment")
                self.assertEqual(result.issues, ctx.state.issues)
            with self.subTest(context=kind, case="missing reason"):
                error = self.invalid({k: v for k, v in amend.items() if k != "summary"}, ctx)
                self.assertIn("amendment reason", error)
            with self.subTest(context=kind, case="adjudication forbidden"):
                for field in fields:
                    error = self.invalid(dict(amend, **{field: ["x"]}), ctx)
                    self.assertIn(field, error)

    def test_apply_review_rejects_partial_issue_checks_atomically(self):
        ctx = c17_context()
        review = validate_review(golden_review(), ctx)
        self.assertIsInstance(review, Review)
        first, second = review.issue_checks
        before = asdict(ctx.state)
        cases = (
            ("incomplete checks", replace(review, issue_checks=(first,)), "Incomplete or duplicate issue checks"),
            ("missing refs", replace(review, issue_checks=(first, replace(second, refs=()))),
             "Missing or invalid evidence for B002"),
            ("blank evidence", replace(review, issue_checks=(first, replace(second, evidence=" "))),
             "Missing or invalid evidence for B002"),
            ("invalid disposition",
             replace(review, issue_checks=(first, replace(second, result="reopened"))),
             "Invalid disposition for B002"),
            ("PASS with open issue", replace(review, verdict=VerdictKind.PASS), "PASS with unresolved issues: B002"),
            ("amendment with checks", replace(review, verdict=VerdictKind.PLAN_AMENDMENT),
             "Amendment cannot adjudicate issues"),
        )
        for label, broken, message in cases:
            with self.subTest(case=label):
                with self.assertRaisesRegex(SchemaValidationError, message):
                    apply_review(ctx.state, broken)
                self.assertEqual(asdict(ctx.state), before)
        accepted = apply_review(ctx.state, review)
        self.assertEqual([i.status for i in accepted.issues], [IssueStatus.RESOLVED, IssueStatus.OPEN])
