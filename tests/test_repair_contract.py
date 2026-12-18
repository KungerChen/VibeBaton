"""Phase 32 normalized results and transactional SQLite examples."""
from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

from tests.repair_fixtures import (
    A, B, C, LEGACY_RUN, SUGGESTION, TASK, UNKNOWN_RUN, V1_RUN,
    awaiting_review, candidate, followup_review, initial_review,
)
from vibebaton.db import StateStore
from vibebaton.review_repair import (
    Contract, IssueCheck, IssueStatus, NodeKey, Pending, RepairAttempt, RepairRound,
    Review, ReviewDispatch, apply_review, compatibility_projection, require_contract, select_contract,
)
from vibebaton.schemas import MilestoneSpec, PlanDAG, ReviewVerdict, SchemaValidationError, TaskSpec, VerdictKind


class RepairContractTests(unittest.TestCase):
    def test_version_is_per_run_and_never_inferred_from_lineage(self):
        self.assertEqual(require_contract(LEGACY_RUN), Contract.LEGACY)
        for event in (V1_RUN, dict(V1_RUN, parent_run_id="legacy")):
            self.assertEqual(require_contract(event), Contract.V1)
            self.assertEqual(require_contract(event, has_state=True), Contract.V1)
        for event in (UNKNOWN_RUN, *({"repair_contract": v} for v in (None, True, 1.0, "1", 0))):
            self.assertEqual(select_contract(event), Contract.UNKNOWN)
            with self.assertRaises(SchemaValidationError):
                require_contract(event)
        self.assertEqual(select_contract(LEGACY_RUN, has_state=True), Contract.INCONSISTENT)
        with self.assertRaises(SchemaValidationError):
            require_contract(LEGACY_RUN, has_state=True)

    def test_golden_three_reviews_two_repairs(self):
        # R1 reports two blockers. The same result can safely be replayed.
        start = awaiting_review()
        review = initial_review(start)
        before = copy.deepcopy((start, review))
        first = apply_review(start, review)
        self.assertEqual((start, review), before)
        self.assertEqual(first, apply_review(*before))
        self.assertIs(apply_review(first, copy.deepcopy(review)), first)
        self.assertEqual((first.valid_rejects, first.repairs_used, first.revision), (1, 0, 1))
        self.assertEqual([i.id for i in first.unresolved], ["B001", "B002"])
        self.assertEqual(first.pending.kind, "repair")

        # Dispatch is external. Provider fallback uses two calls in one charged round.
        repair = RepairRound(
            1, "R1", first.candidate, ("B001", "B002"), (A.file,), "worker", "charged",
            (RepairAttempt(1, "worker", "no-write"), RepairAttempt(2, "backup", "patch")),
            candidate(2), (A.file,), "receipt-1",
        )
        attempted = replace(first, rounds=(repair,), repairs_used=1, issues=tuple(
            replace(i, status=IssueStatus.PENDING_REVIEW) for i in first.issues
        ))
        second_request = awaiting_review(2, attempted)
        second = apply_review(second_request, followup_review(second_request))
        self.assertEqual((second.valid_rejects, second.repairs_used), (2, 1))
        self.assertEqual(len(second.rounds[0].attempts), 2)
        self.assertEqual([i.finding for i in second.unresolved], [B, C])
        self.assertEqual([i.history[-1].disposition for i in second.issues],
                         ["resolved", "persistent", "new_finding"])
        self.assertEqual(second.issues[0].status, IssueStatus.RESOLVED)
        self.assertEqual(second.issues[1].first_review_id, "R1")
        self.assertEqual(second.issues[1].last_review_id, "R2")
        projection = json.loads(json.dumps(compatibility_projection(second)))
        self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B002", "B003"])
        legacy = ReviewVerdict.from_dict(projection)
        self.assertEqual([item.suggested_fix for item in legacy.blocking_issues], [B.suggested_fix, C.suggested_fix])
        self.assertIs(apply_review(second, review), second)

        # R3 verifies the whole node, including the already resolved regression guard A.
        repair2 = RepairRound(2, "R2", second.candidate, ("B002", "B003"), (B.file,), "expert",
                              "charged", (RepairAttempt(1, "expert", "patch2"),), candidate(3))
        third = awaiting_review(3, replace(second, repairs_used=2, rounds=(repair, repair2)))
        passed = Review(third.pending.request, "task_reviewer", VerdictKind.PASS, "All presets retained",
                        issue_checks=tuple(IssueCheck(i.id, "resolved", ("G3",), i.finding.verification + " passed")
                                           for i in third.issues), delta_result="related")
        final = apply_review(third, passed)
        self.assertEqual((final.valid_rejects, final.repairs_used, final.pending), (0, 2, None))
        self.assertEqual(compatibility_projection(final)["blocking_issues"], [])
        self.assertEqual([len(i.history) for i in final.issues], [3, 3, 2])
        json.dumps(asdict(final))

    def test_suggestion_does_not_hide_unresolved_B(self):
        start = awaiting_review()
        second = awaiting_review(2, apply_review(start, initial_review(start)))
        review = followup_review(second, (SUGGESTION,))
        old = ReviewVerdict.from_dict({"verdict": "MINOR_FIX", "blocking_issues": [asdict(SUGGESTION)],
                                       "issue_checks": [asdict(c) for c in review.issue_checks]})
        self.assertEqual(old.verdict, VerdictKind.PASS)
        for findings in ((), (SUGGESTION,)):
            result = apply_review(second, replace(review, blocking_issues=findings))
            projection = compatibility_projection(result)
            self.assertEqual(projection["verdict"], "MINOR_FIX")
            self.assertEqual([b["id"] for b in projection["blocking_issues"]], ["B002"])
            self.assertEqual(projection["nitpicks"], [f.message for f in findings])
        with self.assertRaisesRegex(SchemaValidationError, "B002"):
            apply_review(second, replace(review, verdict=VerdictKind.PASS))
        self.assertEqual(len(second.unresolved), 2)

    def test_reopen_and_number_across_cycle(self):
        start = awaiting_review()
        second = awaiting_review(2, apply_review(start, initial_review(start)))
        result = apply_review(second, followup_review(second, ()))
        retry = replace(result, cycle=91, valid_rejects=0, candidate=candidate(3, cycle=91),
                        pending=None, gate_suite=None)
        third = awaiting_review(3, retry)
        review = Review(third.pending.request, "delegate", VerdictKind.MAJOR_REWORK, "A regressed", (C,), (
            IssueCheck("B001", "reopened", ("H1",), "H1 removes the A guard"),
            IssueCheck("B002", "resolved", ("G3",), "B retained"),
        ))
        reopened = apply_review(third, review)
        self.assertEqual([i.id for i in reopened.unresolved], ["B001", "B003"])
        self.assertEqual(reopened.issues[0].history[-1].disposition, "regression")
        self.assertEqual(reopened.issues[0].first_review_id, "R1")
        self.assertEqual(reopened.valid_rejects, 1)
        with self.assertRaisesRegex(SchemaValidationError, "B001"):
            apply_review(third, replace(review, blocking_issues=(A,)))

    def test_only_actionable_findings_count(self):
        state = awaiting_review()
        review = initial_review(state)
        for tier in ("suggestion", "known_limitation"):
            result = apply_review(state, replace(review, blocking_issues=(replace(A, tier=tier),)))
            self.assertEqual(result.valid_rejects, 0)
            self.assertTrue(result.reviews[-1].downgrade_reason)
            self.assertEqual(compatibility_projection(result)["downgraded_from"], "MINOR_FIX")
        blockers = (replace(A, tier="typo"), replace(A, line=42, message="Preset  A is overwritten"), B)
        result = apply_review(state, replace(review, blocking_issues=blockers))
        self.assertEqual(len(result.issues), 2)
        self.assertEqual(result.reviews[-1].review.blocking_issues, blockers)
        for bad in (
            replace(review, blocking_issues=()), replace(review, blocking_issues=(), escalate_reason="upgrade"),
            replace(review, blocking_issues=(SUGGESTION,), escalate_reason="upgrade"),
            replace(review, blocking_issues=(replace(A, criterion=""),)),
            replace(review, verdict=VerdictKind.PASS),
        ):
            with self.assertRaises(SchemaValidationError):
                apply_review(state, bad)
        next_state = awaiting_review(2, result)
        amendment = Review(next_state.pending.request, "reviewer", VerdictKind.PLAN_AMENDMENT, "Expand scope")
        amended = apply_review(next_state, amendment)
        self.assertEqual((amended.issues, amended.valid_rejects), (result.issues, 1))
        self.assertEqual(amended.pending.kind, "amendment")

    def test_atomic_evidence_and_request_checks(self):
        state = awaiting_review()
        review = initial_review(state)
        first = apply_review(state, review)
        second = awaiting_review(2, first)
        followup = followup_review(second)
        a, b = followup.issue_checks
        for checks in ((a,), (a, a), (a, replace(b, refs=("G1",))), (a, replace(b, evidence=""))):
            with self.assertRaises(SchemaValidationError):
                apply_review(second, replace(followup, issue_checks=checks))
        with self.assertRaises(SchemaValidationError):
            apply_review(second, replace(review, summary="conflict"))
        with self.assertRaises(SchemaValidationError):
            apply_review(second, replace(review, request=replace(review.request, review_id="late")))
        with self.assertRaises(SchemaValidationError):
            replace(second, gate_suite=first.gate_suite)
        with self.assertRaises(SchemaValidationError):
            replace(second, pending=Pending("review", review.request))
        with self.assertRaises(SchemaValidationError):
            replace(second, candidate=replace(second.candidate, tree_sha="f" * 40))
        self.assertEqual(second.issues, first.issues)

    def test_reuse_requires_current_passed_receipt_and_task_node(self):
        for node in (TASK, NodeKey("v1", "milestone", "M1")):
            start = awaiting_review(node=node)
            second = awaiting_review(2, apply_review(start, initial_review(start)))
            third = awaiting_review(3, apply_review(second, followup_review(second, ())))
            request = replace(third.pending.request, required_issue_ids=("B002",), reused=(("B001", "G3"),))
            third = replace(third, pending=Pending("review", request))
            review = Review(request, "reviewer", VerdictKind.PASS, "B retained",
                            issue_checks=(IssueCheck("B002", "resolved", ("H1",), "H1 preserves B"),))
            if node.node_kind == "milestone":
                with self.assertRaisesRegex(SchemaValidationError, "B001"):
                    apply_review(third, review)
                continue
            passed = apply_review(third, review)
            self.assertEqual(passed.issues[0].last_review_id, "R2")
            self.assertEqual(passed.unresolved, ())
            stale = replace(request, reused=(("B001", "G2"),))
            with self.assertRaisesRegex(SchemaValidationError, "B001"):
                apply_review(replace(third, pending=Pending("review", stale)), replace(review, request=stale))
            with self.assertRaises(SchemaValidationError):
                apply_review(replace(third, gate_suite=replace(third.gate_suite, passed=False)), review)

    def test_candidate_id_cannot_be_rebound_after_acceptance(self):
        state = awaiting_review()
        first = apply_review(state, initial_review(state))
        with self.assertRaisesRegex(SchemaValidationError, "identity"):
            replace(first, pending=None, gate_suite=None, candidate=replace(first.candidate, candidate_sha="abc"))
        with self.assertRaises(SchemaValidationError):
            replace(state.pending.request, correction=2)

    def test_node_isolation(self):
        original = awaiting_review()
        for node in (NodeKey("other", "task", TASK.target_id), NodeKey("v1", "milestone", TASK.target_id),
                     NodeKey("v1", "task", "M1-T06")):
            state = awaiting_review(node=node)
            with self.assertRaises(SchemaValidationError):
                apply_review(state, initial_review(original))
            self.assertEqual(apply_review(state, initial_review(state)).issues[0].id, "B001")


class RepairStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.rfc = self.repo / "spec.md"
        self.rfc.write_text("Fixture", encoding="utf-8")
        self.path = self.repo / "state.db"
        self.store = StateStore(self.path)

    def create(self, sample=V1_RUN):
        run = self.store.create_run(self.repo, self.rfc, run_id=sample["run_id"])
        self.store.register_plan(run, PlanDAG("1", "small", [
            MilestoneSpec(TASK.target_id, "Example", tasks=[TaskSpec(TASK.target_id, "Task"),
                                                           TaskSpec("idle", "Unreviewed")]),
        ]))
        with self.store._connect() as conn:
            payload = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='run_created'",
                                   (run,)).fetchone()[0]
            # Since M7 every real creation is version 1. Each sample then selects its version explicitly.
            self.assertEqual(json.loads(payload), {"repair_contract": 1})
            conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                         (json.dumps(sample) if "repair_contract" in sample else "{}", run))
            if "parent_run_id" in sample:
                conn.execute("UPDATE runs SET parent_run_id=? WHERE id=?", (sample["parent_run_id"], run))
        return replace(TASK, run_id=run)

    def start(self, node=TASK):
        state = awaiting_review(node=node)
        return self.store.commit_repair(node, state, operation_id="start", expected_revision=None, request_id=None)

    def commit(self, state, change, op):
        return self.store.commit_repair(
            state.node, change, operation_id=op, expected_revision=state.revision,
            request_id=state.pending.request.review_id if state.pending else None,
        )

    def test_empty_legacy_repeated_migration_and_mixed_versions(self):
        legacy = self.create(LEGACY_RUN)
        self.store.update_task("legacy", TASK.target_id, last_review_json={"summary": "old"})
        with self.store._connect() as conn:
            conn.execute("DROP TABLE review_repair_operations")
            conn.execute("DROP TABLE review_repair_state")
        for _ in range(2):
            self.store = StateStore(self.path)
            self.assertIsNone(self.store.get_repair_state(legacy))
            with self.assertRaises(SchemaValidationError):
                self.start(legacy)
            self.assertEqual(json.loads(self.store.get_task("legacy", TASK.target_id)["last_review_json"]),
                             {"summary": "old"})
        future = self.create(UNKNOWN_RUN)
        with self.assertRaises(SchemaValidationError):
            self.start(future)
        child = self.create(dict(V1_RUN, run_id="child", parent_run_id="legacy"))
        for node in (child, self.create()):
            self.assertIsNone(self.store.get_repair_state(node))
            start = self.start(node)
            self.assertEqual(StateStore(self.path).get_repair_state(node), start)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM review_repair_state").fetchone()[0], 2)
            conn.execute("UPDATE events SET payload_json='{}' WHERE run_id='v1' AND kind='run_created'")
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            self.store.get_repair_state(replace(TASK, target_id="idle"))

    def assert_rejected_unchanged(self, state, change):
        events = self.store.get_events("v1")
        with self.assertRaises(SchemaValidationError):
            self.commit(state, change, "invalid")
        self.assertEqual(StateStore(self.path).get_repair_state(state.node), state)
        self.assertEqual(self.store.get_events("v1"), events)

    def test_replayed_sealed_and_voided_results_bind_new_delivery_ids(self):
        self.create()
        node = replace(TASK, node_kind="milestone")
        idle = replace(awaiting_review(node=node), pending=None)
        state = self.store.commit_repair(node, idle, expected_revision=None, request_id=None,
                                         operation_id="start", entry="milestone_repair")
        deliveries = []
        for number in (1, 2, 3):
            item = RepairRound(number, None, state.candidate, (), (A.file,), "expert", "charged")
            if number == 1:
                call = dict(purpose="milestone_repair", cycle=state.cycle, round=number,
                            candidate_id=item.input_candidate.candidate_id, call_id="test-startup-failed",
                            role="critical_executor", model="expert", provider="fixture", attempt=1,
                            artifact_key="fix1", target_id=node.target_id)
                self.assertTrue(self.store.register_repair_call(
                    state, item, last_event=self.store.get_events("v1")[-1]["id"],
                    payload=call, task_id=None, milestone_id=node.target_id))
                charged = self.store.get_repair_state(node)
                result = replace(item, billing_status="voided", void_reason="startup_error")
                with self.assertRaisesRegex(SchemaValidationError, "void evidence"):
                    self.commit(charged, result, "no-proof")
                self.assertEqual(self.store.get_repair_state(node), charged)
                self.store.log_event("v1", "role_completed", actor="critical_executor:expert",
                                     milestone_id=node.target_id,
                                     payload=dict(call, status="error", failure_kind="startup_error", exit_code=127))
            else:
                charged = self.commit(state, item, f"charge-{number}")
                result = replace(item, output_candidate=candidate(number, node), receipt_key=f"gate-{number}")
            state = self.commit(charged, result, f"finish-{number}")
            deliveries.append((charged, result))
            with self.subTest(round=number):
                self.assertEqual(self.commit(charged, result, f"repeat-{number}"), state)

        events = self.store.get_events("v1")
        self.store = StateStore(self.path)
        for charged, result in deliveries:
            key = f"late-{result.round}"
            self.assertEqual(self.commit(charged, result, key), state)
            with self.assertRaisesRegex(SchemaValidationError, "Conflicting"):
                self.commit(charged, replace(result, receipt_key="other"), key)
        self.assertEqual(self.store.get_events("v1"), events)
        self.assertEqual(state.repairs_used, 2)
        self.assertIsNone(self.commit(charged, replace(result, receipt_key="other"), "different"))
        self.assertEqual(self.store.get_repair_state(node), state)
        self.assertEqual(self.store.get_events("v1")[-1]["kind"], "repair_result_discarded")

    def test_first_mechanical_repair_cannot_rebind_candidate(self):
        self.create()
        node = replace(TASK, node_kind="milestone")
        idle = replace(awaiting_review(node=node), pending=None)
        start = self.store.commit_repair(node, idle, expected_revision=None, request_id=None,
                                         operation_id="start", entry="milestone_repair")
        item = RepairRound(1, None, start.candidate, (), (A.file,), "expert", "charged")
        charged = self.commit(start, item, "charge")
        rebound = replace(candidate(2, node), candidate_id="C1")
        self.assert_rejected_unchanged(charged, replace(item, output_candidate=rebound))
        sealed = self.commit(charged, replace(item, output_candidate=candidate(2, node)), "seal")
        next_item = replace(item, round=2, input_candidate=sealed.candidate)
        second = self.commit(sealed, next_item, "charge2")
        self.assert_rejected_unchanged(second, replace(next_item, output_candidate=rebound))

    def test_replacement_preserves_unreviewed_candidate_binding(self):
        self.create()
        start = self.start()
        ready = awaiting_review(2, start)
        newer = self.commit(start, ReviewDispatch(ready.pending.request, ready.gate_suite), "replace")
        for candidate_id in ("C1", "C2"):
            rebound = replace(candidate(3), candidate_id=candidate_id)
            self.assert_rejected_unchanged(newer, ReviewDispatch(
                replace(ready.pending.request, review_id="R3", candidate=rebound),
                replace(ready.gate_suite, candidate=rebound)))

    def test_first_correction_preserves_request_and_suite(self):
        self.create()
        start = self.start()
        corrected = replace(start.pending.request, correction=1)
        rebound = replace(candidate(2), candidate_id="C1")
        self.assert_rejected_unchanged(start, ReviewDispatch(
            replace(corrected, candidate=rebound), replace(start.gate_suite, candidate=rebound)))
        self.assert_rejected_unchanged(start, ReviewDispatch(replace(corrected, evidence=()), start.gate_suite))
        self.assert_rejected_unchanged(start, ReviewDispatch(corrected, None))
        self.assert_rejected_unchanged(start, ReviewDispatch(replace(corrected, review_id="R2"), start.gate_suite))

    def test_original_delivery_after_correction_is_discarded_once(self):
        self.create()
        start = self.start()
        dispatch = ReviewDispatch(replace(start.pending.request, correction=1), start.gate_suite)
        corrected = self.commit(start, dispatch, "correct")
        accepted = self.commit(corrected, initial_review(corrected), "accept")
        for _ in range(2):
            self.assertIsNone(self.commit(start, initial_review(start), "late"))
        self.assertEqual(self.commit(corrected, initial_review(corrected), "duplicate"), accepted)
        self.assertEqual(StateStore(self.path).get_repair_state(TASK), accepted)
        discarded = [json.loads(e["payload_json"]) for e in self.store.get_events("v1")
                     if e["kind"] == "repair_result_discarded"]
        self.assertEqual([e["reason"] for e in discarded], ["stale_revision"])
        with self.assertRaisesRegex(SchemaValidationError, "operation ID"):
            self.commit(corrected, initial_review(corrected), "late")

    def test_golden_persistent_rounds_and_projection(self):
        self.create()
        original = awaiting_review()
        original = replace(original, gate_suite=replace(original.gate_suite, receipt_ids=("G1", "extra")))
        start = self.store.commit_repair(TASK, original, operation_id="start", expected_revision=None,
                                         request_id=None)
        first = self.commit(start, initial_review(start), "accept-1")
        item = RepairRound(1, "R1", first.candidate, ("B001", "B002"), (A.file,), "worker", "charged")
        charged = self.commit(first, item, "dispatch")
        self.assertEqual(self.commit(first, item, "dispatch"), charged)
        finished = self.commit(charged, replace(
            item, attempts=(RepairAttempt(1, "worker", "failed"), RepairAttempt(2, "backup", "patch")),
            output_candidate=candidate(2), changed_paths=(A.file,), receipt_key="receipt",
        ), "finish")
        self.assertEqual(StateStore(self.path).get_repair_state(TASK), finished)
        self.assertEqual(finished.repairs_used, 1)
        ready = awaiting_review(2, finished)
        second = self.commit(finished, ReviewDispatch(ready.pending.request, ready.gate_suite), "request-2")
        result = self.commit(second, followup_review(second), "accept-2")
        self.assertEqual(result, apply_review(second, followup_review(second)))
        self.assertEqual(self.commit(start, initial_review(start), "accept-1"), result)
        self.assertEqual(StateStore(self.path).get_repair_state(TASK), result)
        task = self.store.get_task("v1", TASK.target_id)
        self.assertEqual(task["review_reject_count"], 2)
        self.assertEqual([i["id"] for i in json.loads(task["last_review_json"])["blocking_issues"]],
                         ["B002", "B003"])
        event = json.loads(self.store.get_events("v1")[-1]["payload_json"])
        self.assertEqual((event["resolved"], event["persistent"], event["new_finding"]),
                         (["B001"], ["B002"], ["B003"]))
        self.assertNotIn(B.message, json.dumps(event))

        item2 = RepairRound(2, "R2", result.candidate, ("B002", "B003"), (B.file,), "expert", "charged")
        charged2 = self.commit(result, item2, "dispatch-2")
        sealed = self.commit(charged2, replace(item2, output_candidate=candidate(3)), "finish-2")
        ready = awaiting_review(3, sealed)
        third = self.commit(sealed, ReviewDispatch(ready.pending.request, ready.gate_suite), "request-3")
        passed = Review(third.pending.request, "task_reviewer", VerdictKind.PASS, "Verified",
                        issue_checks=tuple(IssueCheck(i.id, "resolved", ("G3",), "Passed") for i in third.issues),
                        delta_result="related")
        final = self.commit(third, passed, "accept-3")
        restored = StateStore(self.path).get_repair_state(TASK)
        self.assertEqual(restored, final)
        self.assertEqual({a.review.request.review_id: a.gate_suite for a in restored.reviews},
                         {"R1": start.gate_suite, "R2": second.gate_suite, "R3": third.gate_suite})
        self.assertEqual((final.valid_rejects, final.repairs_used, final.pending), (0, 2, None))
        self.assertEqual([len(i.history) for i in final.issues], [3, 3, 2])
        task = self.store.get_task("v1", TASK.target_id)
        self.assertEqual(task["review_reject_count"], 0)
        self.assertEqual(json.loads(task["last_review_json"])["blocking_issues"], [])

    def test_only_explicit_entry_can_create_state_and_dispatch_without_review(self):
        self.create()
        for node, entry in ((TASK, "takeover"), (replace(TASK, node_kind="milestone"), "milestone_repair")):
            idle = replace(awaiting_review(node=node), pending=None)
            with self.assertRaises(SchemaValidationError):
                self.store.commit_repair(node, idle, expected_revision=None, request_id=None, operation_id="start")
            self.assertIsNone(self.store.get_repair_state(node))
            start = self.store.commit_repair(node, idle, expected_revision=None, request_id=None,
                                             operation_id="start", entry=entry)
            item = RepairRound(1, None, start.candidate, (), (A.file,), "expert", "charged")
            charged = self.commit(start, item, "charge")
            with self.assertRaises(SchemaValidationError):
                self.commit(charged, replace(item, round=2), "duplicate")
            sealed = self.commit(charged, replace(item, output_candidate=candidate(2, node)), "seal")
            # RFC §2 / AC07: both entries charge the work record. Only a
            # milestone spends review budget before its first valid rejection.
            self.assertEqual(len(sealed.rounds), 1)
            self.assertEqual(sealed.rounds[0].billing_status, "charged")
            self.assertEqual(sealed.valid_rejects, 0)
            self.assertEqual(StateStore(self.path).get_repair_state(node), sealed)
            if node == TASK:
                self.assertEqual(sealed.repairs_used, 0)
                with self.assertRaises(SchemaValidationError):
                    self.commit(sealed, replace(item, round=2, input_candidate=sealed.candidate), "skip-review")
            else:
                self.assertEqual(sealed.repairs_used, 1)
            ready = awaiting_review(2, sealed)
            reviewed = self.commit(sealed, ReviewDispatch(ready.pending.request, ready.gate_suite), "review-next")
            rejected = self.commit(reviewed, initial_review(reviewed), "reject-next")
            second = RepairRound(2, "R2", rejected.candidate, tuple(i.id for i in rejected.unresolved),
                                 (A.file,), "expert", "charged")
            again = self.commit(rejected, second, "repair-next")
            self.assertEqual(again.valid_rejects, 1)
            self.assertEqual(again.repairs_used, 1 if node == TASK else 2)
            self.assertEqual(StateStore(self.path).get_repair_state(node), again)

    def test_same_ids_isolated_and_suggestions_preserve_open_issue(self):
        self.create()
        for node in (TASK, replace(TASK, node_kind="milestone"), replace(TASK, target_id="idle")):
            start = self.start(node)
            first = self.commit(start, initial_review(start), "accept")
            self.assertEqual(first.issues[0].id, "B001")
        ready = awaiting_review(2, first)
        second = self.commit(first, ReviewDispatch(ready.pending.request, ready.gate_suite), "queue")
        before = self.store.get_events("v1")
        with self.assertRaisesRegex(SchemaValidationError, "B002"):
            self.commit(second, replace(followup_review(second, ()), verdict=VerdictKind.PASS), "bad-pass")
        self.assertEqual(self.store.get_events("v1"), before)
        self.assertEqual(self.store.get_repair_state(node), second)
        self.commit(second, followup_review(second, (SUGGESTION,)), "followup")
        task = self.store.get_task("v1", "idle")
        self.assertEqual([i["id"] for i in json.loads(task["last_review_json"])["blocking_issues"]], ["B002"])
        milestone = self.store.get_milestones("v1")[0]
        self.assertEqual(len(json.loads(milestone["review_json"])["blocking_issues"]), 2)
        self.assertEqual(self.store.get_repair_state(TASK).valid_rejects, 1)

    def test_rollback_even_after_event_insert_and_retry(self):
        self.create()
        start = self.start()
        before = self.store.get_events("v1")
        with self.store._connect() as conn:
            conn.execute("""CREATE TRIGGER fault AFTER INSERT ON events BEGIN
                            SELECT RAISE(ABORT, 'injected'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected"):
            self.commit(start, initial_review(start), "accept")
        self.assertEqual(self.store.get_events("v1"), before)
        self.assertEqual(self.store.get_repair_state(TASK), start)
        task = self.store.get_task("v1", TASK.target_id)
        self.assertEqual((task["review_reject_count"], task["last_review_json"]), (0, None))
        with self.store._connect() as conn:
            conn.execute("DROP TRIGGER fault")
        self.assertEqual(self.commit(start, initial_review(start), "accept").valid_rejects, 1)

    def test_stale_revision_and_request_concurrent_replay_and_void_once(self):
        self.create()
        start = self.start()
        ready = awaiting_review(2, start)
        newer = self.commit(start, ReviewDispatch(ready.pending.request, ready.gate_suite), "replace")
        for _ in range(2):
            self.assertIsNone(self.commit(start, initial_review(start), "late"))
        self.assertIsNone(self.store.commit_repair(TASK, initial_review(newer), operation_id="wrong-id",
                                                   expected_revision=newer.revision, request_id="R1"))
        self.assertIsNone(self.commit(newer, initial_review(start), "wrong-candidate"))
        self.assertEqual(self.store.get_repair_state(TASK), newer)
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(lambda op: self.commit(newer, initial_review(newer), op), ("one", "two"))
        self.assertEqual(a, b)
        self.assertEqual(a.valid_rejects, 1)
        with self.assertRaises(SchemaValidationError):
            self.commit(newer, replace(initial_review(newer), summary="conflict"), "one")
        item = RepairRound(1, "R2", a.candidate, ("B001", "B002"), (A.file,), "worker", "charged")
        charged = self.commit(a, item, "dispatch")
        void = replace(item, billing_status="voided", void_reason="not dispatched")
        with self.assertRaisesRegex(SchemaValidationError, "void evidence"):
            self.commit(charged, void, "void")
        from tests.test_repair_recovery import record_nonstart

        record_nonstart(self.store, charged, "dispatch")
        void = replace(void, void_reason="startup_error")
        refunded = self.commit(charged, void, "void/0/1/dispatch")
        self.assertEqual(self.commit(charged, void, "void/0/1/dispatch"), refunded)
        self.assertEqual((refunded.repairs_used, refunded.valid_rejects), (0, 1))
        kinds = [e["kind"] for e in self.store.get_events("v1")]
        self.assertEqual(kinds.count("repair_result_discarded"), 3)
        self.assertEqual(kinds.count("review_issues_updated"), 1)
        self.assertEqual(kinds.count("repair_round_voided"), 1)
