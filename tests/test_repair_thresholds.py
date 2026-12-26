"""Repair threshold and early-escalation matrices over the fixed routing fixtures."""
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from tests.test_repair_routing import EXPERT, WORKER, initial, repaired, reviewed, routing
from vibebaton import review_repair as rr
from vibebaton.schemas import SchemaValidationError, VerdictKind


def base_for(kind):
    return WORKER if kind == "task" else EXPERT


def node_state(kind="task", target="T1", limit=2):
    if target == "T1":
        return initial(kind, limit)
    state = initial(kind, limit)
    node = rr.NodeKey("run", kind, target)
    return replace(state, node=node, candidate=replace(state.candidate, node=node))


def seal_mechanical(state, target, changed=("a.py",)):
    number = len(state.rounds) + 1
    item = rr.RepairRound(number, state.pending.request.review_id if state.pending else None,
                          state.candidate, tuple(i.id for i in state.unresolved), changed,
                          target.spec, "charged")
    registered = rr.apply_round(state, item)
    output = replace(registered.candidate, candidate_id=f"c{number}", candidate_sha=f"sha{number}",
                     tree_sha=f"t{number}")
    return rr.apply_round(registered, replace(item, output_candidate=output, changed_paths=changed,
                                             attempts=(rr.RepairAttempt(1, target.spec, f"call-{number}"),)))


def register_round(state, decision, changed=("a.py",)):
    number = len(state.rounds) + 1
    item = rr.RepairRound(number, state.pending.request.review_id if state.pending else None,
                          state.candidate, tuple(i.id for i in state.unresolved), changed,
                          decision.planned.spec, "charged")
    return rr.apply_round(state, item), item


def review_keys(state):
    if state.node.node_kind == "milestone":
        prefix = f"milestone/{state.node.target_id}/"
        return tuple(prefix + issue.id for issue in state.issues)
    return tuple(issue.id for issue in state.issues)


def queue_request(state):
    request = rr.ReviewRequest(f"r{len(state.reviews)}", state.candidate, "full",
                               review_keys(state), (rr.EvidenceRef("diff", "change", "receipt"),))
    suite = rr.GateSuite("suite-" + request.review_id, state.candidate, True)
    return rr.queue_review(state, rr.ReviewDispatch(request, suite))


def upgrade_count(*decisions):
    return sum(1 for decision in decisions if decision.option and decision.option.capability_upgrade)


class RepairThresholdTests(unittest.TestCase):
    def test_valid_rejects_count_same_persistent_and_different_issues(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            upgraded = replace(base, effort="high")
            for label, second_new, persistent in (("same", 0, True), ("different", 1, False)):
                with self.subTest(kind=kind, case=label):
                    state = reviewed(initial(kind), new=1)
                    self.assertEqual((state.valid_rejects, state.repairs_used), (1, 0))
                    first = rr.choose_repair(state, routing())
                    self.assertEqual(first.action, "dispatch")
                    self.assertEqual(first.reason, "minor_fix")
                    self.assertEqual(first.option, rr.RepairOption(base))
                    state = repaired(state, first)
                    route = replace(routing(), writer=base, tried=(base,))
                    state = reviewed(state, new=second_new, persistent=persistent)
                    self.assertEqual((state.valid_rejects, state.repairs_used), (2, 1))
                    if persistent:
                        self.assertEqual([issue.id for issue in state.issues], ["B001"])
                        self.assertEqual(state.issues[0].history[-1].disposition, "persistent")
                    else:
                        self.assertEqual([issue.id for issue in state.issues], ["B001", "B002"])
                        self.assertEqual([issue.history[-1].disposition for issue in state.issues],
                                         ["resolved", "new_finding"])
                    second = rr.choose_repair(state, route)
                    self.assertEqual(second.action, "dispatch")
                    self.assertEqual(second.reason, "repeated_rejection")
                    self.assertEqual(second.option, rr.RepairOption(upgraded, capability_upgrade=True))
                    self.assertEqual(second.planned, upgraded)
                    state = repaired(state, second)
                    self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (2, 2, 2))
                    self.assertEqual([item.attempts[0].actual_target for item in state.rounds],
                                     [base.spec, upgraded.spec])
                    self.assertEqual(upgrade_count(first, second), 1)

    def test_five_findings_in_one_rejection_count_once(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            with self.subTest(kind=kind):
                state = reviewed(initial(kind), new=5)
                self.assertEqual([issue.id for issue in state.issues],
                                 [f"B{index:03d}" for index in range(1, 6)])
                self.assertEqual((state.valid_rejects, state.repairs_used), (1, 0))
                first = rr.choose_repair(state, routing())
                self.assertEqual(first.action, "dispatch")
                self.assertEqual(first.reason, "minor_fix")
                self.assertEqual(first.option, rr.RepairOption(base))
                self.assertFalse(first.option.capability_upgrade)
                state = repaired(state, first)
                state = reviewed(state, new=0, persistent=True)
                self.assertEqual(len(state.issues), 5)
                self.assertEqual(state.valid_rejects, 2)
                second = rr.choose_repair(state, replace(routing(), writer=base, tried=(base,)))
                self.assertEqual(second.action, "dispatch")
                self.assertEqual(second.reason, "repeated_rejection")
                self.assertEqual(second.option,
                                 rr.RepairOption(replace(base, effort="high"), capability_upgrade=True))
                state = repaired(state, second)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (2, 2, 2))
                self.assertEqual(upgrade_count(first, second), 1)

    def test_inserted_format_error_does_not_change_rejects_or_upgrades(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            with self.subTest(kind=kind):
                state = reviewed(initial(kind), new=1)
                first = rr.choose_repair(state, routing())
                self.assertEqual(first.option, rr.RepairOption(base))
                state = repaired(state, first)
                route = replace(routing(), writer=base, tried=(base,))
                state = queue_request(state)
                request = state.pending.request
                evidence = rr.CandidateEvidence(state.candidate, request.evidence, state.gate_suite,
                                                {}, False, ())
                context = rr.ReviewContext(state, request, "reviewer@ultra", "invalid-artifact",
                                           (), evidence, {})
                before = asdict(state)
                attempts = ["valid"]
                invalid = rr.validate_review("{broken", context)
                attempts.append("invalid")
                self.assertIsInstance(invalid, rr.ReviewInvalid)
                self.assertEqual((invalid.action, invalid.error),
                                 ("correct", "Invalid review JSON or encoding"))
                self.assertEqual(asdict(state), before)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 1, 1))
                correction = replace(request, correction=1)
                state = rr.queue_review(state, rr.ReviewDispatch(correction, state.gate_suite))
                self.assertEqual(state.pending.request, correction)
                evidence = rr.CandidateEvidence(state.candidate, correction.evidence, state.gate_suite,
                                                {}, False, ())
                context = rr.ReviewContext(state, correction, "reviewer@ultra", "corrected-artifact",
                                           (), evidence, {})
                raw = {
                    "target_id": state.node.target_id,
                    "candidate_id": state.candidate.candidate_id,
                    "verdict": "MINOR_FIX",
                    "summary": "Still failing",
                    "blocking_issues": [],
                    "delta_result": "not_applicable",
                    "issue_checks": [{"id": key, "result": "open", "refs": ["diff"],
                                      "evidence": "Still failing"} for key in review_keys(state)],
                    "change_checks": [],
                    "nitpicks": [],
                }
                accepted = rr.validate_review(raw, context)
                self.assertIsInstance(accepted, rr.Review)
                attempts.append("valid")
                state = rr.apply_review(state, accepted)
                self.assertEqual(attempts, ["valid", "invalid", "valid"])
                self.assertEqual(state.valid_rejects, 2)
                second = rr.choose_repair(state, route)
                self.assertEqual(second.action, "dispatch")
                self.assertEqual(second.reason, "repeated_rejection")
                self.assertEqual(second.option,
                                 rr.RepairOption(replace(base, effort="high"), capability_upgrade=True))
                state = repaired(state, second)
                self.assertEqual((len(attempts), len(state.rounds), state.repairs_used), (3, 2, 2))
                self.assertEqual(upgrade_count(first, second), 1)

    def test_major_rework_escalates_without_resetting_budget(self):
        for kind in ("task", "milestone"):
            with self.subTest(kind=kind, case="first"):
                state = reviewed(initial(kind, limit=2), VerdictKind.MAJOR_REWORK)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 0, 0))
                decision = rr.choose_repair(state, routing())
                self.assertEqual(decision.action, "dispatch")
                self.assertEqual(decision.reason, "major_rework")
                expected = (rr.RepairOption(EXPERT, role_takeover=True, capability_upgrade=True)
                            if kind == "task" else
                            rr.RepairOption(replace(EXPERT, effort="high"), capability_upgrade=True))
                self.assertEqual(decision.option, expected)
                self.assertEqual(decision.planned, expected.target)
                sealed = repaired(state, decision)
                self.assertEqual((sealed.valid_rejects, sealed.repairs_used, len(sealed.rounds)), (1, 1, 1))
                self.assertEqual(sealed.rounds[0].attempts[0].actual_target, expected.target.spec)
        state = reviewed(initial("task", limit=2), VerdictKind.MAJOR_REWORK)
        first = rr.choose_repair(state, routing())
        sealed = repaired(state, first)
        route = replace(routing(), writer=EXPERT, tried=(WORKER, EXPERT))
        again = reviewed(sealed, VerdictKind.MAJOR_REWORK, new=0, persistent=True)
        self.assertEqual((again.valid_rejects, again.repairs_used), (2, 1))
        second = rr.choose_repair(again, route)
        self.assertEqual(second.action, "dispatch")
        self.assertEqual(second.reason, "major_rework")
        self.assertEqual(second.option,
                         rr.RepairOption(replace(EXPERT, effort="high"), capability_upgrade=True))
        self.assertEqual(second.planned, replace(EXPERT, effort="high"))
        sealed = repaired(again, second)
        self.assertEqual((sealed.valid_rejects, sealed.repairs_used, len(sealed.rounds)), (2, 2, 2))
        self.assertEqual(upgrade_count(first, second), 2)
        limited = reviewed(initial("task", limit=1), VerdictKind.MAJOR_REWORK)
        takeover = rr.choose_repair(limited, routing())
        self.assertEqual(takeover.option, rr.RepairOption(EXPERT, role_takeover=True,
                                                          capability_upgrade=True))
        limited = repaired(limited, takeover)
        limited = reviewed(limited, VerdictKind.MAJOR_REWORK, new=0, persistent=True)
        self.assertEqual((limited.valid_rejects, limited.repairs_used), (2, 1))
        with patch.object(rr, "preview_repair", side_effect=AssertionError):
            stopped = rr.choose_repair(limited, replace(routing(), writer=EXPERT,
                                                        tried=(WORKER, EXPERT)))
        self.assertEqual(stopped, rr.RepairDecision("stop", "budget_exhausted"))

    def test_regression_proof_escalates_only_with_causal_evidence(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            upgraded = replace(base, effort="high")
            first_only = reviewed(initial(kind, limit=2), new=1)
            review_id = first_only.reviews[-1].review.request.review_id
            self.assertEqual(first_only.issues[0].history[0].disposition, "new_finding")
            uncaused = rr.RegressionProof(review_id, violation="removed guard", changed_path="a.py")
            self.assertFalse(uncaused.verified(first_only))
            self.assertEqual(rr.choose_repair(first_only, replace(routing(), regression=uncaused)).reason,
                             "minor_fix")
            state = seal_mechanical(initial(kind, limit=2), base)
            state = reviewed(state, new=1, cause="diff removed guard", failed_check="passed-check",
                             message="diff removed guard allowing invalid presets through")
            self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)),
                             (1, int(kind == "milestone"), 1))
            review_id = state.reviews[-1].review.request.review_id
            receipts = tuple(dict(candidate=asdict(candidate), scope=kind, target_id=state.node.target_id,
                                  receipt_id="passed-check", gate_suite_id="suite-" + review_id if code else "previous",
                                  passed=not code, exit_code=code, command="run guard")
                             for candidate, code in ((state.rounds[-1].input_candidate, 0), (state.candidate, 1)))
            for label, proof in (
                ("same_check", rr.RegressionProof(review_id, "passed-check", "passed-check")),
                ("cause_and_change", rr.RegressionProof(review_id, violation="diff removed guard",
                                                        changed_path="a.py")),
            ):
                with self.subTest(kind=kind, proof=label):
                    self.assertTrue(proof.verified(state, receipts))
                    decision = rr.choose_repair(state, replace(routing(), writer=base, tried=(base,),
                                                              regression=proof, receipts=receipts))
                    self.assertEqual(decision.action, "dispatch")
                    self.assertEqual(decision.reason, "regression")
                    self.assertEqual(decision.option,
                                     rr.RepairOption(upgraded, capability_upgrade=True))
                    self.assertEqual(decision.planned, upgraded)
            for label, proof in (
                ("wrong_review", rr.RegressionProof("other-review", "passed-check", "passed-check")),
                ("different_check", rr.RegressionProof(review_id, "passed-check", "failed-check")),
                ("unchanged_file", rr.RegressionProof(review_id, violation="old defect",
                                                      changed_path="old.py")),
                ("missing_cause", rr.RegressionProof(review_id, changed_path="a.py")),
            ):
                with self.subTest(kind=kind, rejected=label):
                    self.assertFalse(proof.verified(state, receipts))
                    decision = rr.choose_repair(state, replace(routing(), writer=base, tried=(base,),
                                                              regression=proof, receipts=receipts))
                    self.assertEqual(decision.action, "dispatch")
                    self.assertEqual(decision.reason, "minor_fix")
                    self.assertEqual(decision.option, rr.RepairOption(base))
                    self.assertFalse(decision.option.capability_upgrade)

    def test_budget_matrix_counts_rounds_and_upgrades(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            expected_by_number = (base, replace(base, effort="high"), replace(base, effort="max"))
            for limit in range(4):
                with self.subTest(kind=kind, limit=limit):
                    state = initial(kind, limit=limit)
                    if limit == 0:
                        if kind == "task":
                            self.assertEqual(seal_mechanical(state, base).repairs_used, 0)
                        rejected = reviewed(state)
                        with self.assertRaises(SchemaValidationError):
                            rr.apply_round(rejected, rr.RepairRound(
                                1, rejected.pending.request.review_id, rejected.candidate,
                                ("B001",), ("a.py",), base.spec, "charged"))
                    route = routing()
                    decisions = []
                    expected_targets = expected_by_number[:limit]
                    for review_number in range(1, limit + 2):
                        state = reviewed(state, new=1 if review_number == 1 else 0,
                                         persistent=review_number > 1)
                        self.assertEqual(state.valid_rejects, review_number)
                        self.assertEqual(state.repairs_used, min(review_number - 1, limit))
                        if review_number <= limit:
                            decision = rr.choose_repair(state, route)
                            decisions.append(decision)
                            target = expected_targets[review_number - 1]
                            self.assertEqual(decision.action, "dispatch")
                            self.assertEqual(decision.reason,
                                             "minor_fix" if review_number == 1 else "repeated_rejection")
                            self.assertEqual(decision.option,
                                             rr.RepairOption(target,
                                                             capability_upgrade=review_number > 1))
                            self.assertEqual(decision.planned, target)
                            state = repaired(state, decision)
                            route = replace(route, writer=target, tried=(*route.tried, target))
                            self.assertEqual(state.rounds[-1].attempts[0].actual_target, target.spec)
                            self.assertEqual((state.repairs_used, len(state.rounds)),
                                             (review_number, review_number))
                        else:
                            before = asdict(state)
                            with patch.object(rr, "preview_repair", side_effect=AssertionError):
                                decision = rr.choose_repair(state, route)
                            decisions.append(decision)
                            self.assertEqual(decision, rr.RepairDecision("stop", "budget_exhausted"))
                            self.assertEqual(asdict(state), before)
                    self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)),
                                     (limit + 1, limit, limit))
                    self.assertEqual(upgrade_count(*decisions), max(0, limit - 1))
                    self.assertEqual(len([item for item in decisions if item.action == "dispatch"]), limit)
                    self.assertEqual([item.attempts[0].actual_target for item in state.rounds],
                                     [target.spec for target in expected_targets])

    def test_node_limit_override_is_isolated_per_node(self):
        task_a = node_state("task", "T1", limit=1)
        task_b = node_state("task", "T2", limit=3)
        milestone = node_state("milestone", "M1", limit=2)
        task_a = reviewed(task_a, new=1)
        first_a = rr.choose_repair(task_a, routing())
        self.assertEqual(first_a.option, rr.RepairOption(WORKER))
        task_a = repaired(task_a, first_a)
        task_a = reviewed(task_a, new=0, persistent=True)
        with patch.object(rr, "preview_repair", side_effect=AssertionError):
            stop_a = rr.choose_repair(task_a, replace(routing(), writer=WORKER, tried=(WORKER,)))
        self.assertEqual(stop_a, rr.RepairDecision("stop", "budget_exhausted"))
        self.assertEqual((task_a.node.target_id, task_a.valid_rejects, task_a.repairs_used,
                          len(task_a.rounds)), ("T1", 2, 1, 1))
        route_b = routing()
        decisions_b = []
        expected_targets = (WORKER, replace(WORKER, effort="high"), replace(WORKER, effort="max"))
        state_b = task_b
        for number, target in enumerate(expected_targets, 1):
            state_b = reviewed(state_b, new=1 if number == 1 else 0, persistent=number > 1)
            self.assertEqual(state_b.valid_rejects, number)
            decision = rr.choose_repair(state_b, route_b)
            decisions_b.append(decision)
            self.assertEqual(decision.action, "dispatch")
            self.assertEqual(decision.option, rr.RepairOption(target, capability_upgrade=number > 1))
            state_b = repaired(state_b, decision)
            route_b = replace(route_b, writer=target, tried=(*route_b.tried, target))
        state_b = reviewed(state_b, new=0, persistent=True)
        with patch.object(rr, "preview_repair", side_effect=AssertionError):
            stop_b = rr.choose_repair(state_b, route_b)
        self.assertEqual(stop_b, rr.RepairDecision("stop", "budget_exhausted"))
        decisions_b.append(stop_b)
        self.assertEqual((state_b.node.target_id, state_b.valid_rejects, state_b.repairs_used,
                          len(state_b.rounds)), ("T2", 4, 3, 3))
        self.assertEqual(upgrade_count(*decisions_b), 2)
        route_m = routing()
        milestone = reviewed(milestone, new=1)
        first_m = rr.choose_repair(milestone, route_m)
        self.assertEqual(first_m.option, rr.RepairOption(EXPERT))
        milestone = repaired(milestone, first_m)
        route_m = replace(route_m, writer=EXPERT, tried=(EXPERT,))
        milestone = reviewed(milestone, new=0, persistent=True)
        second_m = rr.choose_repair(milestone, route_m)
        self.assertEqual(second_m.option, rr.RepairOption(replace(EXPERT, effort="high"),
                                                          capability_upgrade=True))
        milestone = repaired(milestone, second_m)
        route_m = replace(route_m, writer=replace(EXPERT, effort="high"),
                          tried=(EXPERT, replace(EXPERT, effort="high")))
        milestone = reviewed(milestone, new=0, persistent=True)
        with patch.object(rr, "preview_repair", side_effect=AssertionError):
            stop_m = rr.choose_repair(milestone, route_m)
        self.assertEqual(stop_m, rr.RepairDecision("stop", "budget_exhausted"))
        self.assertEqual((milestone.node.target_id, milestone.valid_rejects, milestone.repairs_used,
                          len(milestone.rounds)), ("M1", 3, 2, 2))
        self.assertEqual(upgrade_count(first_m, second_m), 1)
        with self.assertRaises(SchemaValidationError):
            initial("task", limit=-1)

    def test_only_milestone_mechanical_gate_uses_review_budget(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            with self.subTest(kind=kind):
                used = int(kind == "milestone")
                state = seal_mechanical(initial(kind, limit=2), base)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (0, used, 1))
                first_round = state.rounds[0]
                self.assertIsNone(first_round.trigger_review_id)
                self.assertEqual(first_round.planned_target, base.spec)
                self.assertEqual(first_round.attempts[0].actual_target, base.spec)
                self.assertEqual(first_round.output_candidate, state.candidate)
                self.assertIsNone(state.pending)
                self.assertIsNone(state.gate_suite)
                state = reviewed(state, new=1)
                self.assertEqual((state.valid_rejects, state.repairs_used), (1, used))
                route = replace(routing(), writer=base, tried=(base,))
                only_left = rr.choose_repair(state, route)
                self.assertEqual(only_left.action, "dispatch")
                self.assertEqual(only_left.reason, "minor_fix")
                self.assertEqual(only_left.option, rr.RepairOption(base))
                state = repaired(state, only_left)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, used + 1, 2))
                self.assertEqual([item.round for item in state.rounds], [1, 2])
                again = reviewed(state, new=0, persistent=True)
                self.assertEqual((again.valid_rejects, again.repairs_used), (2, used + 1))
                if kind == "task":
                    second = rr.choose_repair(again, route)
                    self.assertTrue(second.option.capability_upgrade)
                    self.assertEqual(repaired(again, second).repairs_used, 2)
                    self.assertEqual(again.rounds[1].input_candidate, first_round.output_candidate)
                    self.assertEqual(again.rounds[1].issue_ids, ("B001",))
                    continue
                before = asdict(again)
                with patch.object(rr, "preview_repair", side_effect=AssertionError):
                    stopped = rr.choose_repair(again, route)
                self.assertEqual(stopped, rr.RepairDecision("stop", "budget_exhausted"))
                self.assertEqual(asdict(again), before)
                self.assertEqual(upgrade_count(only_left, stopped), 0)

    def test_scope_deferral_round_zero_is_excluded_from_budget(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            with self.subTest(kind=kind):
                start = initial(kind, limit=1)
                with self.assertRaises(SchemaValidationError):
                    rr.apply_round(start, rr.RepairRound(0, None, start.candidate, (), ("a.py",),
                                                         base.spec, "charged"))
                advanced = replace(start.candidate, candidate_id="c0-r0",
                                   candidate_sha="r0sha", tree_sha="r0tree")
                state = replace(start, candidate=advanced, superseded_candidates=(start.candidate,))
                self.assertEqual((state.valid_rejects, state.repairs_used, state.rounds), (0, 0, ()))
                state = reviewed(state, new=1)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 0, 0))
                decision = rr.choose_repair(state, routing())
                self.assertEqual(decision.action, "dispatch")
                self.assertEqual(decision.reason, "minor_fix")
                self.assertEqual(decision.option, rr.RepairOption(base))
                state = repaired(state, decision)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 1, 1))
                self.assertEqual(state.rounds[0].round, 1)
                self.assertEqual(state.rounds[0].input_candidate, advanced)
                state = reviewed(state, new=0, persistent=True)
                self.assertEqual((state.valid_rejects, state.repairs_used), (2, 1))
                with patch.object(rr, "preview_repair", side_effect=AssertionError):
                    stopped = rr.choose_repair(state, routing())
                self.assertEqual(stopped, rr.RepairDecision("stop", "budget_exhausted"))

    def test_voided_round_refunds_once_and_is_excluded_from_budget(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            with self.subTest(kind=kind):
                state = reviewed(initial(kind, limit=1), new=1)
                first = rr.choose_repair(state, routing())
                self.assertEqual(first.action, "dispatch")
                self.assertEqual(first.option, rr.RepairOption(base))
                charged, item = register_round(state, first)
                self.assertEqual((charged.valid_rejects, charged.repairs_used, len(charged.rounds)),
                                 (1, 1, 1))
                self.assertEqual(charged.candidate, state.candidate)
                self.assertEqual(charged.pending, state.pending)
                self.assertIsNone(charged.rounds[0].output_candidate)
                with self.assertRaises(SchemaValidationError):
                    rr.apply_round(charged, replace(item, billing_status="voided", void_reason=" "))
                void = replace(item, billing_status="voided", void_reason="auth expired before dispatch")
                refunded = rr.apply_round(charged, void)
                self.assertEqual((refunded.valid_rejects, refunded.repairs_used, len(refunded.rounds)),
                                 (1, 0, 1))
                self.assertEqual(refunded.rounds[-1].billing_status, "voided")
                self.assertEqual(refunded.rounds[-1].void_reason, "auth expired before dispatch")
                self.assertEqual(refunded.candidate, state.candidate)
                self.assertEqual(refunded.pending, state.pending)
                self.assertEqual(rr.apply_round(charged, void), refunded)
                with self.assertRaises(SchemaValidationError):
                    rr.apply_round(refunded, void)
                retry = rr.choose_repair(refunded, routing())
                self.assertEqual(retry.action, "dispatch")
                self.assertEqual(retry.reason, "minor_fix")
                self.assertEqual(retry.option, rr.RepairOption(base))
                sealed = repaired(refunded, retry)
                self.assertEqual((sealed.valid_rejects, sealed.repairs_used, len(sealed.rounds)),
                                 (1, 1, 2))
                self.assertEqual([round_item.round for round_item in sealed.rounds], [1, 2])
                self.assertEqual([round_item.billing_status for round_item in sealed.rounds],
                                 ["voided", "charged"])
                self.assertEqual(sealed.rounds[1].attempts[0].actual_target, base.spec)
                self.assertEqual(sealed.rounds[1].trigger_review_id, "r0")
                with self.assertRaises(SchemaValidationError):
                    rr.apply_round(sealed, replace(item, billing_status="voided",
                                                   void_reason="late void"))
                route = replace(routing(), writer=base, tried=(base,))
                again = reviewed(sealed, new=0, persistent=True)
                self.assertEqual((again.valid_rejects, again.repairs_used), (2, 1))
                with patch.object(rr, "preview_repair", side_effect=AssertionError):
                    stopped = rr.choose_repair(again, route)
                self.assertEqual(stopped, rr.RepairDecision("stop", "budget_exhausted"))
                self.assertEqual(upgrade_count(first, retry, stopped), 0)

    def test_stop_reasons_when_no_upgrade_target_exists(self):
        for kind in ("task", "milestone"):
            base = base_for(kind)
            high = replace(base, effort="high")
            maxed = replace(base, effort="max")
            with self.subTest(kind=kind):
                state = reviewed(initial(kind, limit=3), new=1)
                first = rr.choose_repair(state, routing())
                state = repaired(state, first)
                state = reviewed(state, new=0, persistent=True)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)),
                                 (2, 1, 1))
                if kind == "task":
                    single = routing(rr.RepairSeat(WORKER, "default"))
                else:
                    single = routing(rr.RepairSeat(EXPERT, "default", "expert"))
                for label, route, reason in (
                    ("highest", replace(single, writer=base, tried=(high, maxed)),
                     "levels_exhausted"),
                    ("no_target", replace(single, writer=base, tried=(base,),
                                          unverifiable=frozenset((high, maxed))),
                     "no_eligible_upgrade"),
                    ("locked_node", routing(rr.RepairSeat(base, "node")), "locked"),
                    ("locked_pinned", routing(rr.RepairSeat(base, "pinned")), "locked"),
                ):
                    with self.subTest(kind=kind, case=label):
                        before = asdict(state)
                        decision = rr.choose_repair(state, route)
                        self.assertEqual(decision, rr.RepairDecision("stop", reason))
                        self.assertIsNone(decision.option)
                        self.assertIsNone(decision.planned)
                        self.assertEqual(asdict(state), before)
                        self.assertEqual((state.valid_rejects, state.repairs_used,
                                          len(state.rounds)), (2, 1, 1))

    def test_milestone_two_distinct_defects_then_pass_in_order(self):
        state = initial("milestone", limit=2)
        route = routing()
        state = reviewed(state, new=1)
        self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 0, 0))
        first = rr.choose_repair(state, route)
        self.assertEqual(first.action, "dispatch")
        self.assertEqual(first.reason, "minor_fix")
        self.assertEqual(first.option, rr.RepairOption(EXPERT))
        self.assertEqual(first.planned, EXPERT)
        state = repaired(state, first)
        self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (1, 1, 1))
        self.assertEqual((state.rounds[0].round, state.rounds[0].trigger_review_id,
                          state.rounds[0].planned_target, state.rounds[0].attempts[0].actual_target),
                         (1, "r0", EXPERT.spec, EXPERT.spec))
        route = replace(route, writer=EXPERT, tried=(EXPERT,))
        state = reviewed(state, new=1)
        self.assertEqual(state.valid_rejects, 2)
        self.assertEqual([issue.id for issue in state.issues], ["B001", "B002"])
        self.assertEqual([issue.history[-1].disposition for issue in state.issues],
                         ["resolved", "new_finding"])
        upgraded = replace(EXPERT, effort="high")
        second = rr.choose_repair(state, route)
        self.assertEqual(second.action, "dispatch")
        self.assertEqual(second.reason, "repeated_rejection")
        self.assertEqual(second.option, rr.RepairOption(upgraded, capability_upgrade=True))
        self.assertEqual(second.planned, upgraded)
        state = repaired(state, second)
        self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (2, 2, 2))
        self.assertEqual((state.rounds[1].round, state.rounds[1].trigger_review_id,
                          state.rounds[1].planned_target, state.rounds[1].attempts[0].actual_target),
                         (2, "r1", upgraded.spec, upgraded.spec))
        self.assertEqual([item.attempts[0].actual_target for item in state.rounds],
                         [EXPERT.spec, upgraded.spec])
        self.assertEqual([item.output_candidate.candidate_id for item in state.rounds], ["c1", "c2"])
        self.assertEqual(upgrade_count(first, second), 1)
        with self.assertRaises(SchemaValidationError):
            reviewed(state, VerdictKind.PASS, new=0, persistent=True)
        route = replace(route, writer=upgraded, tried=(EXPERT, upgraded))
        final = reviewed(state, VerdictKind.PASS, new=0, persistent=False)
        self.assertEqual((final.valid_rejects, final.repairs_used, final.pending), (0, 2, None))
        self.assertEqual((len(final.reviews), len(final.rounds)), (3, 2))
        self.assertEqual([issue.status for issue in final.issues],
                         [rr.IssueStatus.RESOLVED, rr.IssueStatus.RESOLVED])
        self.assertEqual(rr.choose_repair(final, route),
                         rr.RepairDecision("stop", "budget_exhausted"))

    def test_control_and_budget_precede_escalation_without_target(self):
        for kind in ("task", "milestone"):
            with self.subTest(kind=kind, case="controls"):
                state = reviewed(initial(kind, limit=2), VerdictKind.MAJOR_REWORK)
                review_id = state.reviews[-1].review.request.review_id
                route = replace(routing(),
                                regression=rr.RegressionProof(review_id, "passed", "passed"))
                before = asdict(state)
                for control in ("stop", "pause", "permission", "limit", "unknown_write"):
                    with patch.object(rr, "preview_repair", side_effect=AssertionError):
                        decision = rr.choose_repair(state, replace(route, control=control))
                    self.assertEqual(decision, rr.RepairDecision("stop", control))
                    self.assertEqual(asdict(state), before)
                self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)),
                                 (1, 0, 0))
            for used in (0, 1):
                with self.subTest(kind=kind, used=used):
                    if used == 0:
                        state = reviewed(initial(kind, limit=0), VerdictKind.MAJOR_REWORK)
                    else:
                        first = reviewed(initial(kind, limit=1), VerdictKind.MAJOR_REWORK)
                        dispatch = rr.choose_repair(first, routing())
                        self.assertEqual(dispatch.action, "dispatch")
                        self.assertTrue(dispatch.option.capability_upgrade)
                        sealed = repaired(first, dispatch)
                        state = reviewed(sealed, VerdictKind.MAJOR_REWORK, new=0, persistent=True)
                    review_id = state.reviews[-1].review.request.review_id
                    route = replace(routing(),
                                    regression=rr.RegressionProof(review_id, "passed", "passed"))
                    self.assertEqual((state.valid_rejects, state.repairs_used), (used + 1, used))
                    before = asdict(state)
                    for control in (None, "pause", "limit"):
                        live = route if control is None else replace(route, control=control)
                        with patch.object(rr, "preview_repair", side_effect=AssertionError):
                            decision = rr.choose_repair(state, live)
                        self.assertEqual(decision,
                                         rr.RepairDecision("stop", control or "budget_exhausted"))
                        self.assertEqual(asdict(state), before)
                    self.assertEqual((state.valid_rejects, state.repairs_used), (used + 1, used))


if __name__ == "__main__":
    unittest.main()
