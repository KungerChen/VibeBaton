"""Offline matrix for complete repair deltas, suspicion flags and forged evidence."""
import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from vibebaton.evidence import MaterialNeedsSplit, MaterialTooLarge, build_repair_material, freeze_repair_rfc
from vibebaton.review_repair import (
    Candidate, CandidateEvidence, ChangeBlock, CommandReceipt, Coverage, CriterionRef, DeltaManifest,
    EvidenceRef, FileDelta, Finding, GateSuite, Issue, IssueEvent, IssueImpact, IssueStatus, NodeKey,
    NodeState, OuterScope, Pending, RepairAttempt, RepairBaseline, RepairItem, RepairPath, RepairReceipt,
    RepairRound, RepairScope, Review, ReviewContext, ReviewInvalid, ReviewRequest, ValidationRound,
    apply_review, check_repair_delta, repair_worker_input, select_required_issues, validate_gate_suite,
    validate_repair_receipt, validate_review,
)
from vibebaton.schemas import CriterionBinding, SchemaValidationError, TaskSpec

PRESET = "presets/starter_2tier.baton.json"
TEST = "tests/test_presets.py"
DELETE_TEST = "tests/test_legacy_presets.py"
CATALOG = "src/vibebaton/model_catalog.py"
NODE = NodeKey("run", "task", "T1")
BEFORE = Candidate(NODE, 0, "C17", "base", "before", "tree1")
AFTER = replace(BEFORE, candidate_id="C18", candidate_sha="after", tree_sha="tree2")
BASE = RepairBaseline(BEFORE, 1)
OUTER = OuterScope(("presets/**", "tests/**"))
PATH_PRESET = RepairPath("B002", PRESET, "modify", "responsible preset")
PATH_TEST = RepairPath("B002", TEST, "create", "regression test")
SCOPE = RepairScope(BASE, OUTER, ("B002",), (PATH_PRESET, PATH_TEST))
ROW = dict(id="B002", action="as_suggested", files=[PRESET], reason="fix preset lookup",
           verification="reproduced the failure and reran the preset test")
EDIT = FileDelta(PRESET, "modify", (ChangeBlock("H1", "preset lookup patch"),))
CRITERIA = (
    CriterionRef("AC-11", "a" * 64, 11, "Preserve the accepted preset list."),
    CriterionRef("AC-12", "b" * 64, 12, "Fix the lookup without touching catalog logic."),
    CriterionRef("AC-13", "c" * 64, 13, "Cover the regression with a test."),
)
FINDING_A = Finding(PRESET, "behavior", "preset is overwritten", "AC-11", "preserve preset",
                    "run preset test", 11)
FINDING_B = Finding(PRESET, "behavior", "lookup returns wrong preset", "AC-12", "fix lookup",
                    "run lookup test", 12)
FINDING_C = Finding(TEST, "behavior", "regression test removed", "AC-13", "restore regression test",
                    "run regression test", 13)
SUGGESTION = {"message": "rename local variable", "tier": "suggestion"}
RFC_TEXT = (
    "## Verification & Acceptance Criteria\n"
    "11. Preserve the accepted preset list.\n"
    "12. Fix the lookup without touching catalog logic.\n"
    "13. Cover the regression with a test.\n"
)


def receipt(*rows, scope=SCOPE):
    return validate_repair_receipt(
        json.dumps(dict(candidate_id=scope.baseline.candidate.candidate_id, repairs=rows)), scope)


def manifest(*files, baseline=BASE, candidate=AFTER, complete=True):
    return DeltaManifest(baseline, candidate, tuple(files), complete=complete)


def finding_payload(finding, **changes):
    payload = dict(asdict(finding))
    payload["related_paths"] = []
    payload.update(changes)
    return payload


def issue(issue_id, finding, status=IssueStatus.OPEN, *, review_id="R16", candidate_id="C17"):
    disposition = {
        IssueStatus.OPEN: "new_finding",
        IssueStatus.REOPENED: "regression",
        IssueStatus.RESOLVED: "resolved",
        IssueStatus.PENDING_REVIEW: "persistent",
    }[status]
    return Issue(issue_id, finding, status,
                 (IssueEvent(review_id, candidate_id, "task_reviewer", status, disposition,
                             "reported in initial review", ("H1",)),))


def change_check(block_id="H1", *, result="related", issue_ids=("B001", "B002"), evidence=None, **extra):
    item = dict(id=block_id, result=result, issue_ids=list(issue_ids),
                evidence=evidence or f"{block_id} is linked to the repair.")
    item.update(extra)
    return item


def context(*, blocks=1, suspicious=("H1",), delta_present=None, delta_complete=True,
            gate_receipts=("G1",), bindings=None, refs=None, issues=None, criteria=CRITERIA,
            candidate=AFTER, suite_id="S17", review_id="R17"):
    if issues is None:
        issues = (issue("B001", FINDING_A), issue("B002", FINDING_B))
    if refs is None:
        refs = tuple(EvidenceRef(f"H{i}", "change", f"{candidate.tree_sha}/diff/{i}")
                     for i in range(1, blocks + 1))
        refs += tuple(EvidenceRef(g, "gate", f"{candidate.tree_sha}/gate/{g}") for g in gate_receipts)
        refs += (EvidenceRef("F1", "file", f"{candidate.tree_sha}/file/F1"),)
    present = blocks > 0 if delta_present is None else delta_present
    suite = GateSuite(suite_id, candidate, True, tuple(gate_receipts))
    evidence = CandidateEvidence(candidate, refs, suite, bindings or {},
                                 delta_present=present, suspicious_ids=suspicious,
                                 delta_complete=delta_complete)
    state = NodeState(NODE, 0, 2, candidate, gate_suite=suite, issues=issues)
    selection = select_required_issues(state, evidence, {})
    request = ReviewRequest(review_id, candidate, "task", selection.required_issue_ids, refs,
                            reused=selection.reused)
    state = replace(state, pending=Pending("review", request))
    return ReviewContext(state, request, "task_reviewer", f"raw-{review_id}", criteria, evidence, {})


def payload(*, verdict="MINOR_FIX", delta_result="related", change_checks=(), blocking_issues=(),
            issue_checks=None, summary="preset repair verified"):
    if issue_checks is None:
        issue_checks = [
            dict(id="B001", result="resolved", refs=["H1", "G1"],
                 evidence="H1 preserves the preset and G1 passed."),
            dict(id="B002", result="open", refs=["H1"], evidence="H1 does not fix the lookup."),
        ]
    return dict(target_id=NODE.target_id, candidate_id=AFTER.candidate_id, verdict=verdict,
                summary=summary, blocking_issues=list(blocking_issues), delta_result=delta_result,
                issue_checks=list(issue_checks), change_checks=list(change_checks), nitpicks=[])


class RepairDeltaTests(unittest.TestCase):
    def review(self, raw, ctx):
        result = validate_review(raw, ctx)
        self.assertIsInstance(result, Review, f"unexpected error: {result}")
        return result

    def invalid(self, raw, ctx, *, action="correct", contains=None):
        before = asdict(ctx.state)
        error = validate_review(raw, ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, action)
        self.assertEqual(before, asdict(ctx.state))
        if contains is not None:
            self.assertIn(contains, error.error)
        return error.error

    def material(self, ctx, artifacts, *, max_chars=1_000_000):
        if not hasattr(self, "_material"):
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            root = Path(temp.name)
            source = root / "live.md"
            source.write_text(RFC_TEXT, encoding="utf-8")
            run_dir = root / "run"
            digest = freeze_repair_rfc(run_dir, source)
            self._material = (run_dir, digest)
        run_dir, digest = self._material
        spec = TaskSpec(NODE.target_id, "Preset repair", "Keep the repair scoped to its preset and test",
                        allowed_paths=[PRESET], verify_cmd="python -m unittest tests.test_presets")
        return build_repair_material("rereview", run_dir=run_dir, expected_hash=digest,
                                     state=ctx.state, spec=spec, evidence=ctx.evidence,
                                     artifacts=artifacts, max_chars=max_chars)

    def test_fifty_regular_blocks_allow_empty_change_checks(self):
        blocks = tuple(ChangeBlock(f"H{i}", f"@@ -{i},1 +{i},1 @@\n-preset_{i}\n+preset_{i}_fixed\n")
                       for i in range(1, 51))
        delta = manifest(FileDelta(PRESET, "modify", blocks))
        self.assertEqual([b.id for b in delta.files[0].blocks], [f"H{i}" for i in range(1, 51)])
        self.assertEqual(len({b.digest for b in blocks}), 50)
        self.assertEqual(delta.suspicious_ids, ())
        checked = check_repair_delta(SCOPE, delta, receipt(ROW))
        self.assertTrue(checked.ok, checked.violations)
        self.assertEqual(checked.associations, (("B002", PRESET),))

        ctx = context(blocks=50, suspicious=())
        self.assertEqual([ref.id for ref in ctx.request.evidence if ref.kind == "change"],
                         [f"H{i}" for i in range(1, 51)])
        review = self.review(payload(change_checks=[]), ctx)
        self.assertEqual(review.delta_result, "related")
        self.assertEqual(review.change_checks, ())
        accepted = apply_review(ctx.state, review)
        self.assertEqual(accepted.valid_rejects, 1)
        self.assertEqual(accepted.pending.kind, "repair")
        self.assertEqual([i.id for i in accepted.unresolved], ["B002"])

        artifacts = {"F1": "preset registry content", "G1": '{"passed":true}'}
        artifacts.update({b.id: b.content for b in blocks})
        material = self.material(ctx, artifacts, max_chars=200_000)
        data = json.loads(material.content)
        self.assertEqual([data["artifacts"][f"H{i}"] for i in range(1, 51)],
                         [b.content for b in blocks])
        self.assertEqual(data["evidence"]["suspicious_ids"], [])

    def test_overlong_delta_tail_regression_is_not_truncated(self):
        blocks = tuple(ChangeBlock(f"H{i}", f"@@ -{i},1 +{i},1 @@\n" + "x" * 900 + "\n")
                       for i in range(1, 51))
        tail = ChangeBlock("H51",
                           "@@ -520,1 +520,1 @@\n-" + "a" * 40_000 + "\n+unrelated regression\n",
                           "regression outside the approved function")
        all_blocks = (*blocks, tail)
        delta = manifest(FileDelta(PRESET, "modify", all_blocks))
        self.assertGreater(sum(len(b.content) for b in all_blocks), 40_000)
        self.assertEqual(delta.suspicious_ids, ("H51",))
        self.assertEqual(len(tail.digest), 64)
        self.assertTrue(check_repair_delta(SCOPE, delta, receipt(ROW)).ok)

        ctx = context(blocks=51, suspicious=("H51",))
        error = self.invalid(payload(change_checks=[]), ctx, contains="Missing change_checks")
        self.assertIn("H51", error)
        artifacts = {"F1": "preset registry content", "G1": '{"passed":true}'}
        artifacts.update({b.id: b.content for b in all_blocks})
        material = self.material(ctx, artifacts, max_chars=500_000)
        data = json.loads(material.content)
        self.assertEqual(data["artifacts"]["H51"], tail.content)
        self.assertIn("unrelated regression", material.content)
        self.assertEqual(len(data["artifacts"]), 53)
        with self.assertRaises(MaterialTooLarge):
            self.material(ctx, artifacts, max_chars=len(material.content) - 1)
        with self.assertRaises(MaterialNeedsSplit):
            self.material(replace(ctx, evidence=replace(ctx.evidence, delta_complete=False)), artifacts)
        with self.assertRaisesRegex(SchemaValidationError, "evidence reference"):
            self.material(replace(ctx, evidence=replace(ctx.evidence, suspicious_ids=("H99",))),
                          artifacts)
        with self.assertRaisesRegex(SchemaValidationError, "evidence reference"):
            self.material(ctx, dict(artifacts, G2="forged receipt"))

        resolved = [
            dict(id="B001", result="resolved", refs=["H1", "G1"],
                 evidence="H1 preserves the preset and G1 passed."),
            dict(id="B002", result="resolved", refs=["H1"], evidence="H1 fixes the preset lookup."),
        ]
        raw = payload(verdict="MINOR_FIX", delta_result="unrelated", issue_checks=resolved,
                      blocking_issues=[SUGGESTION, finding_payload(FINDING_C)],
                      change_checks=[change_check("H51", result="unrelated", issue_ids=(),
                                                  new_issue_index=1,
                                                  evidence="H51 adds an unrelated regression in the tail.")])
        review = self.review(raw, ctx)
        self.assertEqual(review.change_checks[0].new_issue_index, 1)
        state = apply_review(ctx.state, review)
        self.assertEqual(state.valid_rejects, 1)
        self.assertEqual([i.id for i in state.unresolved], ["B003"])
        self.assertEqual(state.issues[-1].finding, FINDING_C)
        self.invalid(dict(raw, delta_result="related"), ctx, contains="delta_result contradicts change_checks")

    def test_suspicion_requires_one_explanation_per_flagged_block(self):
        ctx = context(blocks=50, suspicious=("H37", "H50"))
        checks = [change_check("H37", issue_ids=("B002",)),
                  change_check("H50", issue_ids=("B001", "B002"))]
        review = self.review(payload(change_checks=checks), ctx)
        self.assertEqual([c.id for c in review.change_checks], ["H37", "H50"])
        error = self.invalid(payload(change_checks=checks[:1]), ctx, contains="Missing change_checks")
        self.assertIn("H50", error)
        self.invalid(payload(change_checks=[checks[0], checks[0], checks[1]]), ctx,
                     contains="Unexpected or duplicate change_checks.id")
        self.invalid(payload(change_checks=[*checks, change_check("H99")]), ctx,
                     contains="Unexpected or duplicate change_checks.id")

        single = context(blocks=50, suspicious=("H1",))
        base = payload(change_checks=[change_check("H1")])
        self.review(base, single)
        optional = self.review(payload(change_checks=[change_check("H1"), change_check("H50")]), single)
        self.assertEqual([c.id for c in optional.change_checks], ["H1", "H50"])
        for invalid_checks in (
            [],
            [change_check("H1"), change_check("H1")],
            [change_check("H51")],
            [change_check("H1", issue_ids=())],
            [change_check("H1", issue_ids=("B999",))],
            [change_check("H1", issue_ids=("B001", "B001"))],
            [change_check("H1", result="resolved")],
            [dict(change_check("H1"), evidence=" ")],
            [dict(change_check("H1"), evidence=None)],
            [{key: value for key, value in change_check("H1").items() if key != "id"}],
            [change_check("H1", issue_ids="B002")],
        ):
            with self.subTest(checks=invalid_checks):
                self.invalid(dict(base, change_checks=invalid_checks), single)

        forged = context(blocks=2, suspicious=("H99",))
        error = self.invalid(payload(change_checks=[]), forged, contains="Missing change_checks")
        self.assertIn("H99", error)
        self.invalid(payload(change_checks=[change_check("H99")]), forged,
                     contains="Unexpected or duplicate change_checks.id")

    def test_h_numbering_and_file_records(self):
        def check(files, **overrides):
            data = manifest(*files)
            if overrides:
                data = replace(data, **overrides)
            return check_repair_delta(SCOPE, data, receipt(ROW))

        cases = (
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"), ChangeBlock("H2", "b"),
                                           ChangeBlock("H4", "d"))),), "Invalid block H3"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"), ChangeBlock("H2", "b"),
                                           ChangeBlock("H2", "c"))),), "Invalid block H3"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H2", "a"),)),), "Invalid block H1"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", ""),)),), "Invalid block H1"),
            ((FileDelta(PRESET, "modify", ()),), "Invalid file record"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"),)),
              FileDelta(TEST, "create", (ChangeBlock("H1", "b"),))), "Invalid block H2"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"),)),
              FileDelta(PRESET, "modify", (ChangeBlock("H2", "b"),))), "Duplicate path"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"),)),
              FileDelta(TEST, "delete", (ChangeBlock("H2", "b"),))), "Unauthorized or undeclared delete"),
            ((FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"),), source=TEST),), "Invalid file record"),
            ((FileDelta(PRESET, "rename", (ChangeBlock("H1", "a"),)),), "Invalid file record"),
            ((FileDelta(PRESET, "touch", (ChangeBlock("H1", "a"),)),), "Invalid file record"),
        )
        for files, expected in cases:
            with self.subTest(expected=expected, files=files):
                result = check(files)
                self.assertFalse(result.ok)
                self.assertTrue(any(expected in violation for violation in result.violations),
                                result.violations)

        for overrides in ({"complete": False}, {"complete": 1}):
            with self.subTest(overrides=overrides):
                result = check((EDIT,), **overrides)
                self.assertFalse(result.ok)
                self.assertIn("Incomplete or empty delta", result.violations)
        empty = check_repair_delta(SCOPE, manifest(), receipt(ROW))
        self.assertFalse(empty.ok)
        self.assertIn("Incomplete or empty delta", empty.violations)
        for after in (replace(AFTER, candidate_id=BEFORE.candidate_id),
                      replace(AFTER, candidate_sha=BEFORE.candidate_sha),
                      replace(AFTER, tree_sha=BEFORE.tree_sha),
                      replace(AFTER, cycle=1),
                      replace(AFTER, node=replace(NODE, target_id="T2"))):
            with self.subTest(after=after):
                result = check((EDIT,), candidate=after)
                self.assertFalse(result.ok)
                self.assertIn("Stale candidate or baseline", result.violations)
        stale_baseline = check((EDIT,), baseline=RepairBaseline(AFTER, 2))
        self.assertFalse(stale_baseline.ok)
        self.assertIn("Stale candidate or baseline", stale_baseline.violations)

        both = manifest(FileDelta(PRESET, "modify", (ChangeBlock("H1", "a"),)),
                        FileDelta(TEST, "create", (ChangeBlock("H2", "b"),)))
        result = check_repair_delta(SCOPE, both, receipt(dict(ROW, files=[PRESET, TEST])))
        self.assertTrue(result.ok, result.violations)
        self.assertEqual(set(result.associations), {("B002", PRESET), ("B002", TEST)})

    def test_receipt_declarations_and_forged_repair_evidence(self):
        files = (FileDelta(PRESET, "modify", (ChangeBlock("H1", "preset patch"),)),
                 FileDelta(TEST, "create", (ChangeBlock("H2", "regression test"),)))
        full = receipt(dict(ROW, files=[PRESET, TEST]))
        result = check_repair_delta(SCOPE, manifest(*files), full)
        self.assertTrue(result.ok, result.violations)
        self.assertEqual(set(result.associations), {("B002", PRESET), ("B002", TEST)})

        omitted = check_repair_delta(SCOPE, manifest(*files), receipt(ROW))
        self.assertFalse(omitted.ok)
        self.assertTrue(any(TEST in violation for violation in omitted.violations), omitted.violations)
        undeclared = check_repair_delta(
            SCOPE, manifest(*files, FileDelta(CATALOG, "modify", (ChangeBlock("H3", "catalog logic"),))),
            full)
        self.assertFalse(undeclared.ok)
        self.assertTrue(any(CATALOG in violation for violation in undeclared.violations),
                        undeclared.violations)
        with self.assertRaises(SchemaValidationError):
            receipt(dict(ROW, files=[PRESET, TEST, CATALOG]))
        unmatched = check_repair_delta(SCOPE, manifest(files[0]),
                                       receipt(dict(ROW, files=[PRESET, TEST])))
        self.assertFalse(unmatched.ok)
        self.assertTrue(any("Unmatched declaration" in violation and TEST in violation
                            for violation in unmatched.violations), unmatched.violations)

        for rows in ((), (ROW, ROW), (dict(ROW, id="B999"),), (dict(ROW, files=[]),),
                     (dict(ROW, files=[PRESET, PRESET]),), (dict(ROW, files=[CATALOG]),),
                     (dict(ROW, action="resolved"),), (dict(ROW, verification=""),),
                     (dict(ROW, reason=" "),), (dict(ROW, action="blocked", reason=""),)):
            with self.subTest(rows=rows), self.assertRaises(SchemaValidationError):
                receipt(*rows)
        for raw in ("", "{}", "not-json",
                    '{"candidate_id":"C17","candidate_id":"C17","repairs":[]}',
                    dict(candidate_id="C18", repairs=[ROW]),
                    dict(candidate_id="C17", repairs=[ROW], extra=1),
                    dict(candidate_id="C17", repairs=[dict(ROW, extra=True)]),
                    dict(candidate_id="C17", repairs=[{k: v for k, v in ROW.items() if k != "files"}]),
                    dict(candidate_id="C17", repairs="not-a-list"),
                    dict(candidate_id="C17", repairs=[ROW, "not-an-object"]),
                    dict(candidate_id="C17", repairs=[dict(ROW, files=PRESET)])):
            with self.subTest(raw=raw), self.assertRaises(SchemaValidationError):
                validate_repair_receipt(raw if isinstance(raw, str) else json.dumps(raw), SCOPE)

        for bad in (
            RepairReceipt(BASE, ()),
            RepairReceipt(BASE, (RepairItem("B999", "as_suggested", "fix", (PRESET,), "ran"),)),
            RepairReceipt(BASE, (RepairItem("B002", "as_suggested", "fix", (CATALOG,), "ran"),)),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(check_repair_delta(SCOPE, manifest(files[0]), bad).ok)

        blocked = receipt(dict(ROW, action="blocked", files=[], reason="needs permission"))
        blocked_result = check_repair_delta(SCOPE, manifest(files[0]), blocked)
        self.assertFalse(blocked_result.ok)
        self.assertIn("Blocked: B002", blocked_result.violations)
        alternative = receipt(dict(ROW, action="alternative", reason="old API must stay compatible"))
        self.assertTrue(check_repair_delta(SCOPE, manifest(files[0]), alternative).ok)

        scoped = RepairScope(BASE, OUTER, ("B002", "B003"),
                             (PATH_PRESET, RepairPath("B003", TEST, "create", "regression")))
        for row in (dict(ROW, files=[TEST]), dict(ROW, id="B003", files=[PRESET])):
            with self.subTest(row=row), self.assertRaises(SchemaValidationError):
                receipt(row, scope=scoped)

    def test_forged_issue_and_request_evidence_rejected(self):
        ctx = context(blocks=1, suspicious=("H1",))
        raw = payload(change_checks=[change_check("H1")])
        self.review(raw, ctx)
        by_id = {
            "B001": dict(id="B001", result="resolved", refs=["H1", "G1"],
                         evidence="H1 preserves the preset and G1 passed."),
            "B002": dict(id="B002", result="open", refs=["H1"],
                         evidence="H1 does not fix the lookup."),
        }
        for checks, fragment in (
            ([by_id["B001"], by_id["B002"], dict(by_id["B002"], id="B999")],
             "Unexpected or duplicate issue_checks.id"),
            ([by_id["B001"], by_id["B002"], by_id["B002"]],
             "Unexpected or duplicate issue_checks.id"),
            ([by_id["B001"]], "Missing issue_checks"),
            ([dict(by_id["B001"], refs=["H1", "H1"]), by_id["B002"]], "Duplicate B001.refs"),
            ([dict(by_id["B001"], result="reopened"), by_id["B002"]], "Invalid result for B001"),
        ):
            with self.subTest(checks=checks):
                error = self.invalid(dict(raw, issue_checks=checks), ctx)
                self.assertIn(fragment, error)

        error = self.invalid(dict(raw, blocking_issues=[finding_payload(FINDING_C, id="B002")]), ctx)
        self.assertIn("New findings cannot assign an id", error)
        error = self.invalid(dict(raw, blocking_issues=[finding_payload(FINDING_B)]), ctx)
        self.assertIn("Use existing ID B002", error)

        forged_request = replace(ctx.request, required_issue_ids=("B001",))
        forged_state = replace(ctx.state, pending=Pending("review", forged_request))
        forged_ctx = replace(ctx, request=forged_request, state=forged_state)
        bare = dict(raw, issue_checks=[by_id["B001"]])
        error = self.invalid(bare, forged_ctx)
        self.assertIn("Incorrect required_issue_ids", error)

        stale_request = replace(ctx.request, evidence=ctx.request.evidence[:-1])
        stale_state = replace(ctx.state, pending=Pending("review", stale_request))
        stale_ctx = replace(ctx, request=stale_request, state=stale_state)
        error = validate_review(raw, stale_ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, "discard")
        self.assertIn("Stale request or candidate evidence", error.error)

    def test_new_issue_index_and_delta_contradictions(self):
        ctx = context(blocks=2, suspicious=("H1",))
        resolved = [
            dict(id="B001", result="resolved", refs=["H1", "G1"],
                 evidence="H1 preserves the preset and G1 passed."),
            dict(id="B002", result="resolved", refs=["H1"], evidence="H1 fixes the lookup."),
        ]
        base_change = change_check("H1", result="unrelated", issue_ids=(), new_issue_index=1,
                                   evidence="H1 introduces an unrelated regression.")
        base = payload(verdict="MINOR_FIX", delta_result="unrelated", issue_checks=resolved,
                       blocking_issues=[SUGGESTION, finding_payload(FINDING_C)],
                       change_checks=[base_change])
        review = self.review(base, ctx)
        self.assertEqual(review.change_checks[0].result, "unrelated")
        self.assertEqual(review.change_checks[0].new_issue_index, 1)
        state = apply_review(ctx.state, review)
        self.assertEqual([(i.id, i.status) for i in state.issues],
                         [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.RESOLVED),
                          ("B003", IssueStatus.OPEN)])
        self.assertEqual(state.valid_rejects, 1)
        self.assertEqual(state.pending.kind, "repair")
        self.assertEqual(state.issues[-1].finding, FINDING_C)

        for index in (0, -1, 2, True, False, 1.0, "1", None, (1,)):
            with self.subTest(index=index):
                error = self.invalid(dict(base, change_checks=[dict(base_change, new_issue_index=index)]), ctx)
                self.assertIn("new_issue_index", error)
        error = self.invalid(dict(base, change_checks=[dict(base_change, result="related")]), ctx)
        self.assertIn("new_issue_index", error)
        without_index = {key: value for key, value in base_change.items() if key != "new_issue_index"}
        error = self.invalid(dict(base, change_checks=[without_index]), ctx)
        self.assertIn("Missing issue association", error)
        error = self.invalid(dict(base, change_checks=[dict(without_index, issue_ids=["B001"])]), ctx)
        self.assertIn("Unrelated change H1 requires an unresolved issue", error)

        open_ctx = context(blocks=2, suspicious=("H1",))
        accepted = self.review(payload(delta_result="unrelated",
                                       change_checks=[change_check("H1", result="unrelated",
                                                                   issue_ids=("B002",))]), open_ctx)
        self.assertEqual(accepted.delta_result, "unrelated")
        self.assertEqual(accepted.change_checks[0].issue_ids, ("B002",))

        related = payload(delta_result="related", change_checks=[change_check("H1", issue_ids=("B002",))])
        self.review(related, open_ctx)
        self.invalid(dict(related, delta_result="unrelated"), open_ctx,
                     contains="delta_result contradicts change_checks")
        self.invalid(dict(base, delta_result="related"), ctx,
                     contains="delta_result contradicts change_checks")
        self.invalid(dict(base, delta_result="not_applicable"), ctx,
                     contains="Invalid delta_result or incomplete delta")

        absent = context(blocks=1, suspicious=(), delta_present=False)
        no_delta_review = self.review(payload(delta_result="not_applicable", change_checks=[]), absent)
        self.assertEqual(no_delta_review.delta_result, "not_applicable")
        self.assertEqual(no_delta_review.change_checks, ())
        self.invalid(payload(delta_result="related", change_checks=[]), absent,
                     contains="Invalid delta_result or incomplete delta")
        self.invalid(payload(delta_result="not_applicable", change_checks=[change_check("H1")]), absent,
                     contains="Unexpected or duplicate change_checks.id")
        partial = context(blocks=1, suspicious=(), delta_complete=False)
        self.invalid(payload(delta_result="related", change_checks=[]), partial,
                     contains="Invalid delta_result or incomplete delta")
        flagged_absent = context(blocks=1, suspicious=("H1",), delta_present=False)
        self.invalid(payload(delta_result="not_applicable", change_checks=[]), flagged_absent,
                     contains="Missing change_checks")
        self.invalid(payload(delta_result="not_applicable", change_checks=[change_check("H1")]),
                     flagged_absent, contains="Unexpected or duplicate change_checks.id")

        no_checks = [
            dict(id="B001", result="resolved", refs=["G1"], evidence="G1 passed."),
            dict(id="B002", result="open", refs=["G1"], evidence="B002 remains open."),
        ]
        empty = context(blocks=0, suspicious=(), delta_present=True)
        self.invalid(payload(delta_result="related", change_checks=[], issue_checks=no_checks), empty,
                     contains="Missing delta blocks")
        no_delta = context(blocks=0, suspicious=(), delta_present=False)
        self.review(payload(delta_result="not_applicable", change_checks=[], issue_checks=no_checks),
                    no_delta)

    def test_unrelated_function_and_mode_change_matrix(self):
        blocks = tuple(ChangeBlock(f"H{i}", f"preset hunk {i}") for i in range(1, 51))
        other = ChangeBlock("H51", "unrelated function patch", "unrelated function in the same file")
        test_blocks = (ChangeBlock("H52", "pytest command patch"), ChangeBlock("H53", "assertion patch"))
        delta = manifest(FileDelta(PRESET, "modify", (*blocks, other)),
                         FileDelta(TEST, "modify", test_blocks, mode_changed=True))
        self.assertEqual(delta.suspicious_ids, ("H51", "H52", "H53"))
        modify_scope = RepairScope(BASE, OUTER, ("B002",),
                                   (PATH_PRESET, RepairPath("B002", TEST, "modify", "regression test")))
        checked = check_repair_delta(modify_scope, delta,
                                     receipt(dict(ROW, files=[PRESET, TEST]), scope=modify_scope))
        self.assertTrue(checked.ok, checked.violations)
        self.assertEqual(set(checked.associations), {("B002", PRESET), ("B002", TEST)})

        ctx = context(blocks=53, suspicious=("H51", "H52", "H53"))
        raw = payload(delta_result="unrelated", change_checks=[
            change_check("H51", result="unrelated", issue_ids=("B002",),
                         evidence="H51 changes an unrelated function."),
            change_check("H52", issue_ids=("B002",)),
            change_check("H53", issue_ids=("B002",)),
        ])
        review = self.review(raw, ctx)
        self.assertEqual({c.id: c.result for c in review.change_checks},
                         {"H51": "unrelated", "H52": "related", "H53": "related"})
        error = self.invalid(dict(raw, change_checks=raw["change_checks"][:2]), ctx,
                             contains="Missing change_checks")
        self.assertIn("H53", error)
        self.invalid(payload(delta_result="unrelated", change_checks=[
            change_check("H52", issue_ids=("B002",)),
            change_check("H53", issue_ids=("B002",)),
        ]), ctx, contains="Missing change_checks")

    def test_test_deletion_and_assertion_weakening_rejected(self):
        scope = RepairScope(BASE, OUTER, ("B002",), (
            PATH_PRESET,
            RepairPath("B002", TEST, "modify", "regression assertion"),
            RepairPath("B002", DELETE_TEST, "delete", "obsolete regression test"),
        ))
        blocks = (ChangeBlock("H1", "preset lookup patch"),
                  ChangeBlock("H2", "-assertEqual(preset, expected)\n+assertTrue(True)",
                              "weakened assertion"),
                  ChangeBlock("H3", "removed legacy regression suite", "deleted test"))
        delta = DeltaManifest(BASE, AFTER, (
            FileDelta(PRESET, "modify", (blocks[0],)),
            FileDelta(TEST, "modify", (blocks[1],)),
            FileDelta(DELETE_TEST, "delete", (blocks[2],)),
        ), True)
        self.assertEqual(delta.suspicious_ids, ("H2", "H3"))
        full = receipt(dict(ROW, files=[PRESET, TEST, DELETE_TEST]), scope=scope)
        checked = check_repair_delta(scope, delta, full)
        self.assertTrue(checked.ok, checked.violations)
        self.assertEqual({path for _, path in checked.associations}, {PRESET, TEST, DELETE_TEST})

        deleted = DeltaManifest(BASE, AFTER, (
            FileDelta(PRESET, "modify", (blocks[0],)),
            FileDelta(TEST, "delete", (ChangeBlock("H2", "removed regression test"),)),
        ), True)
        unauthorized = check_repair_delta(SCOPE, deleted, receipt(dict(ROW, files=[PRESET, TEST])))
        self.assertFalse(unauthorized.ok)
        self.assertTrue(any("Unauthorized or undeclared delete" in violation
                            for violation in unauthorized.violations))

        ctx = context(blocks=3, suspicious=("H2", "H3"))
        delete_finding = replace(FINDING_C, file=DELETE_TEST, message="Removed legacy regression tests")
        weaken_finding = replace(FINDING_C, file=TEST, category="test",
                                 message="Weakened assertion to always true")
        raw = payload(verdict="MINOR_FIX", delta_result="unrelated", issue_checks=[
            dict(id="B001", result="resolved", refs=["H1", "G1"],
                 evidence="H1 preserves the preset and G1 passed."),
            dict(id="B002", result="resolved", refs=["H1"], evidence="H1 fixes the preset lookup."),
        ], blocking_issues=[SUGGESTION, finding_payload(delete_finding), finding_payload(weaken_finding)],
            change_checks=[
                change_check("H2", result="unrelated", issue_ids=(), new_issue_index=2,
                             evidence="H2 weakens the assertion."),
                change_check("H3", result="unrelated", issue_ids=(), new_issue_index=1,
                             evidence="H3 deletes the regression test."),
            ])
        review = self.review(raw, ctx)
        self.assertEqual([(c.id, c.new_issue_index) for c in review.change_checks],
                         [("H2", 2), ("H3", 1)])
        state = apply_review(ctx.state, review)
        self.assertEqual([i.id for i in state.unresolved], ["B003", "B004"])
        self.assertEqual([i.finding for i in state.unresolved], [delete_finding, weaken_finding])
        self.assertEqual((state.valid_rejects, state.pending.kind), (1, "repair"))
        self.invalid(dict(raw, verdict="PASS"), ctx, contains="PASS with unresolved issues")
        self.invalid(dict(raw, delta_result="related"), ctx, contains="delta_result contradicts change_checks")
        bad = [dict(raw["change_checks"][0], new_issue_index=0), raw["change_checks"][1]]
        self.invalid(dict(raw, change_checks=bad), ctx, contains="new_issue_index")

    def test_gate_receipt_matrix_and_current_round_only(self):
        commands = ("python -m unittest tests.test_presets", "python -m pytest tests/test_presets.py")
        validation = ValidationRound(AFTER, "S18", commands)
        first = CommandReceipt(validation, 1, 2, commands[0], "log-1", 0)
        second = CommandReceipt(validation, 2, 2, commands[1], "log-2", 0)
        suite = validate_gate_suite(validation, (first, second), observed=AFTER, clean=True)
        self.assertEqual(suite, GateSuite("S18", AFTER, True, ("G1", "G2")))
        self.assertEqual(validate_gate_suite(validation, (first, second), observed=AFTER, clean=True),
                         suite)

        same = ValidationRound(AFTER, "S19", ("test", "test"))
        a = CommandReceipt(same, 1, 2, "test", "log-a", 0)
        b = CommandReceipt(same, 2, 2, "test", "log-b", 0)
        self.assertEqual(validate_gate_suite(same, (a, b), observed=AFTER, clean=True).receipt_ids,
                         ("G1", "G2"))
        with self.assertRaises(SchemaValidationError):
            validate_gate_suite(same, (a, replace(b, log_key="log-a")), observed=AFTER, clean=True)

        for bad in (
            replace(first, ordinal=0), replace(first, ordinal=3), replace(first, ordinal=True),
            replace(first, ordinal=1.0), replace(first, total=1), replace(first, total=3),
            replace(first, total=True), replace(first, command="other"),
            replace(first, log_key=""), replace(first, log_key=" "),
            replace(first, exit_code=1), replace(first, exit_code=False),
            replace(first, exit_code=0.0), replace(first, exit_code="0"),
            replace(first, environment_error=True), replace(first, environment_error="timeout"),
            replace(first, environment_error=0), replace(first, environment_error=None),
            replace(first, validation=ValidationRound(AFTER, "S-old", commands)),
            replace(first, validation=ValidationRound(BEFORE, "S18", commands)),
        ):
            with self.subTest(bad=bad), self.assertRaises(SchemaValidationError):
                validate_gate_suite(validation, (bad, second), observed=AFTER, clean=True)
        for rows, observed, clean in (((first,), AFTER, True),
                                      ((first, second, first), AFTER, True),
                                      ((first, second), BEFORE, True),
                                      ((first, second), replace(AFTER, candidate_sha="old"), True),
                                      ((first, second), replace(AFTER, tree_sha="dirty"), True),
                                      ((first, second), AFTER, False),
                                      ((first, second), AFTER, None),
                                      ((first, second), AFTER, 1)):
            with self.subTest(rows=rows, observed=observed, clean=clean), \
                    self.assertRaises(SchemaValidationError):
                validate_gate_suite(validation, rows, observed=observed, clean=clean)

        empty = ValidationRound(AFTER, "S20", ())
        self.assertIsNone(validate_gate_suite(empty, (), observed=AFTER, clean=True))
        with self.assertRaises(SchemaValidationError):
            validate_gate_suite(empty, (replace(first, validation=empty, ordinal=1, total=1,
                                                command="test"),), observed=AFTER, clean=True)
        for args in (("", ("test",)), ("S", ("",)), ("S", (" ",))):
            with self.subTest(args=args), self.assertRaises(SchemaValidationError):
                ValidationRound(AFTER, *args)
        for args in (("", AFTER, True, ()), ("S", AFTER, 1, ()), ("S", AFTER, True, ("G1", "G1")),
                     ("S", AFTER, True, (" ",))):
            with self.subTest(args=args), self.assertRaises(SchemaValidationError):
                GateSuite(*args)

        ctx = context(blocks=1, suspicious=("H1",), gate_receipts=("G1", "G2"))
        raw = payload(change_checks=[change_check("H1")])
        self.review(raw, ctx)

        def with_refs(refs):
            evidence = replace(ctx.evidence, refs=refs)
            request = replace(ctx.request, evidence=refs)
            state = replace(ctx.state, pending=Pending("review", request))
            return replace(ctx, state=state, request=request, evidence=evidence)

        base_refs = ctx.request.evidence
        for forged in (
            (*base_refs, EvidenceRef("G3", "gate", "tree/gate/G3")),
            (*base_refs, base_refs[0]),
            tuple(replace(ref, artifact_key=" ") if ref.id == "G1" else ref for ref in base_refs),
            (*base_refs, EvidenceRef("X1", "script", "tree/script/X1")),
            (*base_refs, EvidenceRef(" ", "change", "tree/change/blank")),
        ):
            with self.subTest(forged=forged):
                self.invalid(raw, with_refs(forged), contains="Invalid candidate evidence")
        self.invalid(dict(raw, issue_checks=[
            dict(id="B001", result="resolved", refs=["H1", "G9"], evidence="G9 passed."),
            dict(id="B002", result="open", refs=["H1"], evidence="B002 remains open."),
        ]), ctx, contains="Invalid refs for B001")

        current = CandidateEvidence(AFTER, ctx.request.evidence, ctx.state.gate_suite, {})
        self.assertEqual(current.receipts, {"G1", "G2"})
        for stale in (replace(ctx.state.gate_suite, candidate=BEFORE),
                      replace(ctx.state.gate_suite, passed=False)):
            self.assertEqual(replace(current, gate_suite=stale).receipts, set())

    def test_resolution_proofs_require_current_round(self):
        command = "python -m unittest tests.test_presets"
        proof_coverage = Coverage(CRITERIA[0], command)
        ctx = context(blocks=1, suspicious=("H1",), bindings={"G1": proof_coverage})
        raw = payload(change_checks=[change_check("H1")])
        review = self.review(raw, ctx)
        self.assertEqual(review.resolution_proofs, (("B001", "G1", proof_coverage),))
        state = apply_review(ctx.state, review)
        self.assertEqual((state.issues[0].status, state.issues[1].status),
                         (IssueStatus.RESOLVED, IssueStatus.OPEN))
        accepted = state.reviews[-1]
        self.assertEqual(accepted.gate_suite, ctx.state.gate_suite)
        self.assertEqual(accepted.review.resolution_proofs, (("B001", "G1", proof_coverage),))

        wrong_coverage = Coverage(CRITERIA[1], command)
        wrong_review = self.review(
            payload(change_checks=[change_check("H1")]),
            context(blocks=1, suspicious=("H1",), bindings={"G1": wrong_coverage}))
        self.assertEqual(wrong_review.resolution_proofs, ())
        binding = CriterionBinding("AC-11", 11, CRITERIA[0].text.strip(),
                                   [command + " --changed"], "human_confirmed", True)
        bound_review = self.review(payload(change_checks=[change_check("H1")]),
                                   replace(ctx, bindings=(binding,)))
        self.assertEqual(bound_review.resolution_proofs, ())
        stale = replace(ctx, evidence=replace(ctx.evidence,
                                              gate_suite=replace(ctx.state.gate_suite,
                                                                 gate_suite_id="S-old")))
        error = validate_review(raw, stale)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, "discard")

        evidence = CandidateEvidence(state.candidate, ctx.evidence.refs, state.gate_suite,
                                     {"G1": proof_coverage}, delta_present=True)
        impact = IssueImpact(False, proof_coverage, "G1")
        selection = select_required_issues(state, evidence, {"B001": impact})
        self.assertEqual(selection.reused, (("B001", "G1"),))
        self.assertEqual(selection.required_issue_ids, ("B002",))
        self.assertIn(("B001", "unchanged_and_reverified"), selection.reasons)

        failed_suite = replace(state.gate_suite, passed=False)
        invalid_cases = (
            (state, replace(evidence, bindings={}), {"B001": impact}, "missing_matching_receipt"),
            (state, replace(evidence, gate_suite=replace(state.gate_suite, gate_suite_id="S-old")),
             {"B001": impact}, "missing_matching_receipt"),
            (replace(state, gate_suite=failed_suite), replace(evidence, gate_suite=failed_suite),
             {"B001": impact}, "missing_matching_receipt"),
            (state, replace(evidence, bindings={"G1": wrong_coverage}),
             {"B001": impact}, "missing_matching_receipt"),
            (state, evidence, {"B001": IssueImpact(False, wrong_coverage, "G1")},
             "missing_matching_receipt"),
            (state, evidence, {"B001": replace(impact, receipt_id="G9")}, "missing_matching_receipt"),
            (state, evidence, {"B001": replace(impact, previous=None)}, "missing_matching_receipt"),
            (state, evidence, {"B001": replace(impact, affected=True)}, "affected_or_unknown"),
        )
        for current_state, current_evidence, impacts, reason in invalid_cases:
            with self.subTest(reason=reason, evidence=current_evidence):
                selected = select_required_issues(current_state, current_evidence, impacts)
                self.assertIn("B001", selected.required_issue_ids)
                self.assertNotIn(("B001", "G1"), selected.reused)
                self.assertEqual(dict(selected.reasons)["B001"], reason)

        repair = RepairRound(1, "R17", BEFORE, ("B001", "B002"), (PRESET,), "model", "charged",
                             output_candidate=state.candidate, changed_paths=(PRESET,))
        changed_state = replace(state, rounds=(repair,))
        selected = select_required_issues(changed_state, evidence, {"B001": impact})
        self.assertIn("B001", selected.required_issue_ids)
        self.assertEqual(dict(selected.reasons)["B001"], "affected_or_unknown")

    def test_repair_worker_input_same_baseline_across_model_switch(self):
        criteria = (
            CriterionRef("AC-11", "hash11", 11, "Preserve the preset list."),
            CriterionRef("AC-12", "hash12", 12, "x" * 4000 + "original criterion"),
            CriterionRef("AC-13", "hash13", 13, "Cover the regression with a test."),
        )
        rejected_finding = replace(FINDING_B, file=TEST, criterion="AC-13",
                                   message="regression test removed")
        issues = (issue("B001", FINDING_A, IssueStatus.RESOLVED),
                  issue("B002", FINDING_B, IssueStatus.OPEN),
                  issue("B003", rejected_finding, IssueStatus.REOPENED))
        worker_scope = RepairScope(BASE, OUTER, ("B002", "B003"), (
            RepairPath("B002", PRESET, "modify", "responsible preset"),
            RepairPath("B003", TEST, "create", "regression test"),
        ))
        state = NodeState(NODE, 0, 2, BEFORE, issues=issues)
        data = repair_worker_input(state, worker_scope, criteria, goal="preset repair",
                                   gate_result="failed")
        self.assertEqual([i["id"] for i in data["must_fix"]], ["B002", "B003"])
        self.assertEqual([i["id"] for i in data["must_preserve"]], ["B001"])
        self.assertEqual(data["must_fix"][0]["finding"], asdict(FINDING_B))
        self.assertEqual(data["must_fix"][1]["clause"], asdict(criteria[2]))
        self.assertEqual(data["must_fix"][0]["clause"]["text"], criteria[1].text)
        self.assertEqual(data["baseline"], asdict(BASE))
        self.assertEqual(data["candidate_id"], "C17")
        self.assertEqual(data["allowed_files"], (PRESET, TEST))
        self.assertEqual(data["approved_scope"], [asdict(path) for path in worker_scope.paths])

        active = RepairRound(1, "R1", BEFORE, ("B002", "B003"), worker_scope.allowed_files,
                             "model_a", "charged",
                             attempts=(RepairAttempt(1, "model_a", "no-write"),
                                       RepairAttempt(2, "model_b", "patch")))
        retry = replace(state, rounds=(active,), repairs_used=1)
        switched = replace(retry, rounds=(replace(
            active, planned_target="model_b",
            attempts=(RepairAttempt(1, "model_b", "patch"),)),))
        for current in (state, retry, switched):
            with self.subTest(current=current):
                self.assertEqual(
                    repair_worker_input(current, worker_scope, criteria, goal="preset repair",
                                        gate_result="failed"), data)

        extra_scope = RepairScope(BASE, OUTER, ("B002", "B003"), (
            *worker_scope.paths,
            RepairPath("B002", "presets/review_only_audit.baton.json", "modify", "extra path"),
        ))
        partial_scope = RepairScope(BASE, OUTER, ("B002",), (worker_scope.paths[0],))
        for bad_scope in (
            replace(worker_scope, baseline=replace(BASE, round=2)),
            replace(worker_scope, baseline=RepairBaseline(AFTER, 1)),
        ):
            with self.subTest(bad_scope=bad_scope), self.assertRaises(SchemaValidationError):
                repair_worker_input(switched, bad_scope, criteria, goal="preset repair",
                                    gate_result="failed")
        for bad_scope in (extra_scope, partial_scope):
            with self.subTest(bad_scope=bad_scope), self.assertRaises(SchemaValidationError):
                repair_worker_input(switched, bad_scope, criteria, goal="preset repair",
                                    gate_result="failed")
        for bad_criteria in (criteria[:2],
                             (criteria[0], criteria[1], replace(criteria[2], id="AC-12"))):
            with self.subTest(bad_criteria=bad_criteria), self.assertRaises(SchemaValidationError):
                repair_worker_input(state, worker_scope, bad_criteria, goal="preset repair",
                                    gate_result="failed")

        sealed = RepairRound(1, "R1", BEFORE, ("B002", "B003"), worker_scope.allowed_files,
                             "model_b", "charged",
                             attempts=(RepairAttempt(1, "model_b", "patch"),),
                             output_candidate=AFTER, changed_paths=(PRESET,))
        next_state = NodeState(NODE, 0, 2, AFTER, issues=issues, rounds=(sealed,), repairs_used=1)
        next_baseline = RepairBaseline(AFTER, 2)
        next_scope = replace(worker_scope, baseline=next_baseline)
        next_data = repair_worker_input(next_state, next_scope, criteria, goal="preset repair",
                                        gate_result="failed")
        self.assertEqual(next_data["baseline"], asdict(next_baseline))
        self.assertEqual(next_data["candidate_id"], "C18")
        self.assertEqual([i["id"] for i in next_data["must_fix"]], ["B002", "B003"])
        self.assertEqual([i["id"] for i in next_data["must_preserve"]], ["B001"])
        with self.assertRaises(SchemaValidationError):
            repair_worker_input(next_state, worker_scope, criteria, goal="preset repair",
                                gate_result="failed")

    def test_receipt_baseline_stays_bound_across_rounds(self):
        old_receipt = receipt(ROW)
        next_baseline = RepairBaseline(AFTER, 2)
        next_scope = replace(SCOPE, baseline=next_baseline)
        next_candidate = replace(AFTER, candidate_id="C19", candidate_sha="after2", tree_sha="tree4")
        delta = DeltaManifest(next_baseline, next_candidate,
                              (FileDelta(PRESET, "modify", (ChangeBlock("H1", "second round"),)),), True)
        next_receipt = validate_repair_receipt(
            json.dumps(dict(candidate_id="C18", repairs=[ROW])), next_scope)
        self.assertTrue(check_repair_delta(next_scope, delta, next_receipt).ok)
        for stale_receipt in (old_receipt, replace(next_receipt, baseline=BASE)):
            with self.subTest(stale_receipt=stale_receipt):
                result = check_repair_delta(next_scope, delta, stale_receipt)
                self.assertFalse(result.ok)
                self.assertIn("Stale candidate or baseline", result.violations)
        old_delta = manifest(EDIT)
        result = check_repair_delta(next_scope, old_delta, next_receipt)
        self.assertFalse(result.ok)
        self.assertIn("Stale candidate or baseline", result.violations)

    def test_combined_file_list_gate_receipts_and_change_checks(self):
        commands = ("python -m unittest tests.test_presets", "python -m pytest tests/test_presets.py")
        validation = ValidationRound(AFTER, "S17", commands)
        suite = validate_gate_suite(validation, (
            CommandReceipt(validation, 1, 2, commands[0], "log-1", 0),
            CommandReceipt(validation, 2, 2, commands[1], "log-2", 0),
        ), observed=AFTER, clean=True)
        self.assertEqual(suite, GateSuite("S17", AFTER, True, ("G1", "G2")))

        blocks = tuple(ChangeBlock(f"H{i}", f"preset hunk {i}") for i in range(1, 51))
        blocks = (*blocks[:-1], replace(blocks[-1], suspicion="changed unrelated function"))
        files = (FileDelta(PRESET, "modify", blocks),
                 FileDelta(TEST, "create", (ChangeBlock("H51", "regression test patch"),)))
        delta = manifest(*files)
        self.assertEqual([b.id for f in delta.files for b in f.blocks],
                         [f"H{i}" for i in range(1, 52)])
        self.assertEqual(delta.suspicious_ids, ("H50",))
        full = receipt(dict(ROW, files=[PRESET, TEST]))
        checked = check_repair_delta(SCOPE, delta, full)
        self.assertTrue(checked.ok, checked.violations)
        self.assertEqual(set(checked.associations), {("B002", PRESET), ("B002", TEST)})

        coverage = Coverage(CRITERIA[0], commands[1])
        ctx = context(blocks=51, suspicious=("H50",), gate_receipts=("G1", "G2"),
                      bindings={"G2": coverage})
        self.assertEqual(ctx.state.gate_suite, suite)
        raw = payload(verdict="MINOR_FIX", delta_result="unrelated", change_checks=[
            change_check("H50", result="unrelated", issue_ids=("B002",),
                         evidence="H50 changes an unrelated function."),
        ], issue_checks=[
            dict(id="B001", result="resolved", refs=["H1", "G2"],
                 evidence="H1 preserves the preset and G2 passed."),
            dict(id="B002", result="open", refs=["H1"], evidence="H1 still misses the lookup."),
        ])
        review = self.review(raw, ctx)
        self.assertEqual([c.id for c in review.change_checks], ["H50"])
        self.assertEqual(review.change_checks[0].result, "unrelated")
        self.assertEqual(review.delta_result, "unrelated")
        self.assertEqual(review.resolution_proofs, (("B001", "G2", coverage),))
        state = apply_review(ctx.state, review)
        self.assertEqual(state.valid_rejects, 1)
        self.assertEqual([i.id for i in state.unresolved], ["B002"])
        self.assertEqual(state.pending.kind, "repair")
        self.assertEqual([ref.id for ref in ctx.request.evidence if ref.kind == "change"],
                         [f"H{i}" for i in range(1, 52)])
        self.invalid(dict(raw, verdict="PASS"), ctx, contains="PASS with unresolved issues")


if __name__ == "__main__":
    unittest.main()
