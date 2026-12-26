"""Phase 32 issue-history and counter matrices across rounds and legacy projections."""
from __future__ import annotations

import copy
import json
import unittest
from dataclasses import asdict, replace

from tests.repair_fixtures import (
    A, B, C, SUGGESTION, TASK, awaiting_review, finding, followup_review, initial_review,
)
from vibebaton.review_repair import (
    Finding, IssueCheck, IssueStatus, NodeKey, Review, apply_review, compatibility_projection,
)
from vibebaton.schemas import ReviewVerdict, SchemaValidationError, VerdictKind


OTHER_TASK = NodeKey("v1", "task", "M1-T06")
KNOWN = Finding(
    "src/presets.py", "environment", "External preset directory is unavailable", "AC14",
    "Keep the built-in fallback", "Run test_preserve_external", line=20, tier="known_limitation",
)


def next_review(previous, number: int):
    """Model external repair dispatch by charging one round before the next review request."""
    return awaiting_review(number, replace(previous, repairs_used=previous.repairs_used + 1))


def golden_history():
    """Build the fixed A/B/C three-review, two-repair golden state sequence."""
    start = awaiting_review()
    first_review = initial_review(start)
    first = apply_review(start, first_review)
    second_request = next_review(first, 2)
    second_review = followup_review(second_request)
    second = apply_review(second_request, second_review)
    third_request = next_review(second, 3)
    third_review = Review(
        third_request.pending.request, "task_reviewer", VerdictKind.PASS, "All presets retained",
        issue_checks=tuple(
            IssueCheck(issue.id, "resolved", ("H1", "G3"),
                       f"{issue.id} verified on {third_request.candidate.candidate_id}")
            for issue in third_request.issues
        ),
        delta_result="related",
    )
    final = apply_review(third_request, third_review)
    return {
        "reviews": {"R1": first_review, "R2": second_review, "R3": third_review},
        "states": {"R1": first, "R2": second, "R3": final},
    }


class RepairIssueHistoryTests(unittest.TestCase):
    def test_three_round_history_and_counter_matrix(self):
        history = golden_history()
        rows = (
            (
                "R1", (1, 0, 1),
                (("B001", IssueStatus.OPEN, ("new_finding",), ("R1", "R1")),
                 ("B002", IssueStatus.OPEN, ("new_finding",), ("R1", "R1"))),
                [A, B], ("MINOR_FIX", ["B001", "B002"]),
            ),
            (
                "R2", (2, 1, 2),
                (("B001", IssueStatus.RESOLVED, ("new_finding", "resolved"), ("R1", "R2")),
                 ("B002", IssueStatus.OPEN, ("new_finding", "persistent"), ("R1", "R2")),
                 ("B003", IssueStatus.OPEN, ("new_finding",), ("R2", "R2"))),
                [A, B, C], ("MINOR_FIX", ["B002", "B003"]),
            ),
            (
                "R3", (0, 2, 3),
                (("B001", IssueStatus.RESOLVED, ("new_finding", "resolved", "resolved"), ("R1", "R3")),
                 ("B002", IssueStatus.RESOLVED, ("new_finding", "persistent", "resolved"), ("R1", "R3")),
                 ("B003", IssueStatus.RESOLVED, ("new_finding", "resolved"), ("R2", "R3"))),
                [A, B, C], ("PASS", []),
            ),
        )
        for label, counters, issue_rows, findings, projection_row in rows:
            with self.subTest(round=label):
                state = history["states"][label]
                self.assertEqual((state.valid_rejects, state.repairs_used, state.revision), counters)
                self.assertEqual(
                    [(i.id, i.status, tuple(e.disposition for e in i.history),
                      (i.first_review_id, i.last_review_id)) for i in state.issues],
                    list(issue_rows),
                )
                self.assertEqual([i.finding for i in state.issues], findings)
                projection = compatibility_projection(state)
                self.assertEqual(
                    (projection["verdict"], [item["id"] for item in projection["blocking_issues"]]),
                    projection_row,
                )
        self.assertEqual(history["states"]["R1"].pending.kind, "repair")
        self.assertEqual(history["states"]["R2"].pending.kind, "repair")
        self.assertIsNone(history["states"]["R3"].pending)
        self.assertEqual([len(i.history) for i in history["states"]["R3"].issues], [3, 3, 2])
        json.dumps(asdict(history["states"]["R3"]))

    def test_replaying_accepted_reviews_never_double_counts(self):
        history = golden_history()
        for label in ("R1", "R2", "R3"):
            state = history["states"][label]
            review = history["reviews"][label]
            with self.subTest(round=label):
                snapshot = copy.deepcopy(state)
                self.assertIs(apply_review(state, copy.deepcopy(review)), state)
                self.assertEqual(state, snapshot)
                counters = (state.valid_rejects, state.repairs_used, state.revision)
                with self.assertRaisesRegex(SchemaValidationError, "Conflicting result"):
                    apply_review(state, replace(review, summary="Conflicting replay"))
                self.assertEqual((state.valid_rejects, state.repairs_used, state.revision), counters)
        final = history["states"]["R3"]
        snapshot = copy.deepcopy(final)
        for label in ("R1", "R2"):
            self.assertIs(apply_review(final, copy.deepcopy(history["reviews"][label])), final)
        self.assertEqual(final, snapshot)
        self.assertEqual((final.valid_rejects, final.repairs_used, final.revision), (0, 2, 3))

    def test_recurrence_reopens_original_id_without_allocating_new(self):
        history = golden_history()
        second = history["states"]["R2"]
        third_request = next_review(second, 3)
        review = Review(
            third_request.pending.request, "delegate", VerdictKind.MAJOR_REWORK, "A regressed",
            issue_checks=(
                IssueCheck("B001", "reopened", ("H1",), "H1 removes the A regression guard"),
                IssueCheck("B002", "resolved", ("H1", "G3"), "B retained"),
                IssueCheck("B003", "resolved", ("H1", "G3"), "C retained"),
            ),
            delta_result="related",
        )
        before = copy.deepcopy((second, third_request, review))
        reopened = apply_review(third_request, review)
        self.assertEqual((second, third_request, review), before)
        self.assertEqual([issue.id for issue in reopened.issues], ["B001", "B002", "B003"])
        self.assertEqual(reopened.issues[0].finding, A)
        self.assertEqual(reopened.issues[0].status, IssueStatus.REOPENED)
        self.assertEqual(reopened.issues[0].history[-1].disposition, "regression")
        self.assertEqual(reopened.issues[0].history[-1].review_id, "R3")
        self.assertEqual(reopened.issues[0].history[-1].candidate_id, "C3")
        self.assertEqual(reopened.issues[0].history[-1].reviewer, "delegate")
        self.assertEqual(reopened.issues[0].history[-1].refs, ("H1",))
        self.assertEqual(reopened.issues[0].history[-1].evidence, "H1 removes the A regression guard")
        self.assertEqual(reopened.issues[0].first_review_id, "R1")
        self.assertEqual(reopened.issues[0].last_review_id, "R3")
        self.assertEqual((reopened.valid_rejects, reopened.repairs_used, reopened.revision), (3, 2, 3))
        self.assertEqual(reopened.pending.kind, "repair")
        projection = compatibility_projection(reopened)
        self.assertEqual(projection["verdict"], "MAJOR_REWORK")
        self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B001"])
        self.assertEqual(projection["blocking_issues"][0]["message"], A.message)
        self.assertIs(apply_review(reopened, review), reopened)

    def test_two_tasks_keep_independent_b001_ledgers(self):
        task_a = awaiting_review()
        task_b = awaiting_review(node=OTHER_TASK)
        first_a = apply_review(task_a, initial_review(task_a))
        first_b = apply_review(task_b, initial_review(task_b))
        self.assertEqual([(i.id, i.finding) for i in first_a.issues], [("B001", A), ("B002", B)])
        self.assertEqual([(i.id, i.finding) for i in first_b.issues], [("B001", A), ("B002", B)])
        self.assertEqual((first_a.node, first_b.node), (TASK, OTHER_TASK))
        self.assertEqual((first_a.candidate.node, first_b.candidate.node), (TASK, OTHER_TASK))
        self.assertEqual((first_a.valid_rejects, first_b.valid_rejects), (1, 1))

        second_request_a = next_review(first_a, 2)
        second_review_a = followup_review(second_request_a)
        second_a = apply_review(second_request_a, second_review_a)
        self.assertEqual(
            [(i.id, i.status) for i in second_a.issues],
            [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.OPEN), ("B003", IssueStatus.OPEN)],
        )
        self.assertEqual((second_a.valid_rejects, second_a.repairs_used), (2, 1))
        self.assertEqual([(i.id, i.status, len(i.history)) for i in first_b.issues],
                         [("B001", IssueStatus.OPEN, 1), ("B002", IssueStatus.OPEN, 1)])
        self.assertEqual((first_b.valid_rejects, first_b.repairs_used), (1, 0))
        self.assertIs(apply_review(second_a, copy.deepcopy(second_review_a)), second_a)
        self.assertEqual((first_b.valid_rejects, first_b.repairs_used), (1, 0))

        second_request_b = next_review(first_b, 2)
        second_b = apply_review(second_request_b, followup_review(second_request_b))
        self.assertEqual(
            [(i.id, i.status) for i in second_b.issues],
            [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.OPEN), ("B003", IssueStatus.OPEN)],
        )
        self.assertEqual((second_b.valid_rejects, second_b.repairs_used), (2, 1))
        self.assertEqual(second_b.candidate.node, OTHER_TASK)
        self.assertEqual(second_b.issues[0].first_review_id, "R1")
        self.assertEqual(second_b.issues[0].last_review_id, "R2")
        self.assertEqual([item["id"] for item in compatibility_projection(second_b)["blocking_issues"]],
                         ["B002", "B003"])

    def test_five_blockers_in_one_review_count_one_reject(self):
        state = awaiting_review()
        blockers = tuple(finding(name, line) for name, line in zip("ABCDE", range(11, 16)))
        review = replace(initial_review(state), blocking_issues=blockers)
        before = copy.deepcopy((state, review))
        result = apply_review(state, review)
        self.assertEqual((state, review), before)
        self.assertEqual([issue.id for issue in result.issues], ["B001", "B002", "B003", "B004", "B005"])
        self.assertEqual([issue.finding for issue in result.issues], list(blockers))
        self.assertEqual([issue.history[0].disposition for issue in result.issues], ["new_finding"] * 5)
        self.assertEqual((result.valid_rejects, result.repairs_used, result.revision, result.rounds),
                         (1, 0, 1, ()))
        self.assertEqual(len(result.reviews), 1)
        self.assertEqual(result.reviews[0].review.blocking_issues, blockers)
        self.assertEqual(result.pending.kind, "repair")
        projection = compatibility_projection(result)
        self.assertEqual(projection["verdict"], "MINOR_FIX")
        self.assertEqual([item["id"] for item in projection["blocking_issues"]],
                         ["B001", "B002", "B003", "B004", "B005"])
        self.assertEqual([item["message"] for item in projection["blocking_issues"]],
                         [item.message for item in blockers])
        self.assertIs(apply_review(result, copy.deepcopy(review)), result)
        self.assertEqual((result.valid_rejects, result.repairs_used, result.revision), (1, 0, 1))

    def test_suggestions_and_known_limitations_do_not_increment_counters(self):
        suggestion_alias = replace(SUGGESTION, message="Rename another local variable", tier="nitpick")
        known_alias = replace(KNOWN, message="External preset directory is read-only", tier="limitation")
        rows = (
            ("suggestion", (SUGGESTION,), [SUGGESTION.message], []),
            ("suggestion alias", (suggestion_alias,), [suggestion_alias.message], []),
            ("known limitation", (KNOWN,), [], [asdict(KNOWN)]),
            ("known limitation alias", (known_alias,), [], [asdict(known_alias)]),
            ("suggestion and known limitation", (SUGGESTION, KNOWN),
             [SUGGESTION.message], [asdict(KNOWN)]),
        )
        for label, findings, nitpicks, known in rows:
            with self.subTest(tier=label):
                state = awaiting_review()
                review = replace(initial_review(state), blocking_issues=findings)
                before = copy.deepcopy((state, review))
                result = apply_review(state, review)
                self.assertEqual((state, review), before)
                self.assertEqual((result.valid_rejects, result.repairs_used, result.revision, result.rounds),
                                 (0, 0, 1, ()))
                self.assertEqual(result.issues, ())
                self.assertIsNone(result.pending)
                self.assertEqual(result.reviews[-1].effective_verdict, VerdictKind.PASS)
                self.assertTrue(result.reviews[-1].downgrade_reason)
                self.assertEqual(result.reviews[-1].review.blocking_issues, findings)
                projection = compatibility_projection(result)
                self.assertEqual(projection["verdict"], "PASS")
                self.assertEqual(projection["downgraded_from"], "MINOR_FIX")
                self.assertEqual(projection["blocking_issues"], [])
                self.assertEqual(projection["nitpicks"], nitpicks)
                self.assertEqual(projection["known_limitations"], known)
                legacy = ReviewVerdict.from_dict(json.loads(json.dumps(projection)))
                self.assertEqual(legacy.verdict, VerdictKind.PASS)
                self.assertEqual(legacy.blocking_issues, [])
                self.assertEqual(legacy.nitpicks, nitpicks)
                self.assertEqual(legacy.downgraded_from, "MINOR_FIX")
                self.assertEqual([item.message for item in legacy.known_limitations],
                                 [item["message"] for item in known])
                self.assertIs(apply_review(result, copy.deepcopy(review)), result)
                self.assertEqual((result.valid_rejects, result.repairs_used, result.revision), (0, 0, 1))

    def test_unknown_tier_blocks_and_invalid_rejections_fail(self):
        state = awaiting_review()
        review = initial_review(state)
        unknown = replace(A, tier="typo")
        result = apply_review(state, replace(review, blocking_issues=(unknown,)))
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0].id, "B001")
        self.assertEqual(result.issues[0].finding, unknown)
        self.assertEqual((result.valid_rejects, result.repairs_used, result.revision), (1, 0, 1))
        projection = compatibility_projection(result)
        self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B001"])
        self.assertEqual(projection["known_limitations"], [])
        self.assertEqual(projection["nitpicks"], [])
        for label, invalid in (
            ("empty rejection", replace(review, blocking_issues=())),
            ("suggestion with escalation",
             replace(review, blocking_issues=(SUGGESTION,), escalate_reason="upgrade")),
            ("known limitation with escalation",
             replace(review, blocking_issues=(KNOWN,), escalate_reason="upgrade")),
            ("PASS with blockers", replace(review, verdict=VerdictKind.PASS)),
        ):
            with self.subTest(case=label):
                with self.assertRaises(SchemaValidationError):
                    apply_review(state, invalid)

    def test_duplicate_entries_and_location_changes_share_identity(self):
        variants = (
            ("same finding", A),
            ("moved line", replace(A, line=97)),
            ("symbol only", replace(A, line=None, symbol="PresetRegistry.apply")),
            ("normalized whitespace", replace(A, message="  Preset   A   is overwritten  ")),
            ("different fix wording", replace(A, suggested_fix="Preserve every preset named A",
                                              verification="Run test_preserve_A --verbose")),
        )
        for label, duplicate in variants:
            with self.subTest(variant=label):
                state = awaiting_review()
                blockers = (A, duplicate, B)
                result = apply_review(state, replace(initial_review(state), blocking_issues=blockers))
                self.assertEqual([(i.id, i.finding) for i in result.issues], [("B001", A), ("B002", B)])
                self.assertEqual(result.reviews[-1].review.blocking_issues, blockers)
                self.assertEqual(result.valid_rejects, 1)
                self.assertEqual([len(i.history) for i in result.issues], [1, 1])
                projection = compatibility_projection(result)
                self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B001", "B002"])
                self.assertEqual(projection["blocking_issues"][0]["line"], A.line)
                self.assertEqual(projection["blocking_issues"][0]["suggested_fix"], A.suggested_fix)

    def test_distinct_identity_fields_keep_both_findings(self):
        variants = (
            ("different description", replace(A, message="Preset A is overwritten by defaults")),
            ("different criterion", replace(A, criterion="AC99")),
            ("different category", replace(A, category="compatibility")),
            ("different file", replace(A, file="src/other.py")),
        )
        for label, variant in variants:
            with self.subTest(variant=label):
                state = awaiting_review()
                blockers = (A, variant)
                result = apply_review(state, replace(initial_review(state), blocking_issues=blockers))
                self.assertEqual([(i.id, i.finding) for i in result.issues], [("B001", A), ("B002", variant)])
                self.assertEqual([i.history[0].disposition for i in result.issues], ["new_finding", "new_finding"])
                self.assertEqual(result.valid_rejects, 1)
                projection = compatibility_projection(result)
                self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B001", "B002"])
                self.assertEqual([item["message"] for item in projection["blocking_issues"]],
                                 [A.message, variant.message])

    def test_existing_identity_requires_explicit_id(self):
        history = golden_history()
        first = history["states"]["R1"]
        second = next_review(first, 2)
        repeated_checks = followup_review(second, ())
        for label, repeated in (
            ("same finding", A),
            ("moved line", replace(A, line=77)),
            ("symbol only", replace(A, line=None, symbol="PresetRegistry.apply")),
            ("normalized whitespace", replace(A, message="Preset A  is overwritten")),
        ):
            with self.subTest(variant=label):
                review = replace(repeated_checks, blocking_issues=(repeated,))
                before = copy.deepcopy((second, review))
                with self.assertRaisesRegex(SchemaValidationError, "Use existing ID B001"):
                    apply_review(second, review)
                self.assertEqual((second, review), before)
                self.assertEqual([i.status for i in second.issues], [IssueStatus.OPEN, IssueStatus.OPEN])
        explicit = apply_review(second, repeated_checks)
        self.assertEqual([(i.id, i.status) for i in explicit.issues],
                         [("B001", IssueStatus.RESOLVED), ("B002", IssueStatus.OPEN)])
        self.assertEqual([i.id for i in explicit.unresolved], ["B002"])

    def test_similar_description_creates_new_issue_instead_of_closing_old(self):
        history = golden_history()
        second = next_review(history["states"]["R1"], 2)
        renamed = replace(A, message="Preset A is overwritten by defaults")
        review = Review(
            second.pending.request, "task_reviewer", VerdictKind.MINOR_FIX,
            "A and B remain; A reported in different words",
            blocking_issues=(renamed,),
            issue_checks=(
                IssueCheck("B001", "open", ("H1",), "H1 still overwrites preset A"),
                IssueCheck("B002", "open", ("H1",), "H1 still overwrites preset B"),
            ),
            artifact_key="review-2", delta_result="related",
        )
        result = apply_review(second, review)
        self.assertEqual([i.id for i in result.issues], ["B001", "B002", "B003"])
        self.assertEqual(result.issues[0].status, IssueStatus.OPEN)
        self.assertEqual(result.issues[0].finding, A)
        self.assertEqual(result.issues[2].finding, renamed)
        self.assertEqual([i.history[-1].disposition for i in result.issues],
                         ["persistent", "persistent", "new_finding"])
        self.assertEqual((result.valid_rejects, result.repairs_used), (2, 1))
        self.assertEqual([item["id"] for item in compatibility_projection(result)["blocking_issues"]],
                         ["B001", "B002", "B003"])

    def test_ac34_unresolved_b_and_raw_evidence_survive_empty_new_blockers(self):
        self.assertIsNone(compatibility_projection(awaiting_review()))
        start = awaiting_review()
        first_review = initial_review(start)
        first = apply_review(start, first_review)
        second = next_review(first, 2)
        checks = followup_review(second, ()).issue_checks
        cases = (
            ("empty new blockers", (), [], []),
            ("with suggestion", (SUGGESTION,), [SUGGESTION.message], []),
            ("with known limitation", (KNOWN,), [], [asdict(KNOWN)]),
            ("with suggestion and known limitation", (SUGGESTION, KNOWN),
             [SUGGESTION.message], [asdict(KNOWN)]),
        )
        for label, findings, nitpicks, known in cases:
            with self.subTest(kind=label):
                review = followup_review(second, findings)
                before = copy.deepcopy((second, review))
                result = apply_review(second, review)
                self.assertEqual((second, review), before)
                self.assertEqual((result.valid_rejects, result.repairs_used, result.revision), (2, 1, 2))
                self.assertEqual(result.pending.kind, "repair")
                self.assertEqual([i.id for i in result.unresolved], ["B002"])
                self.assertEqual([i.status for i in result.issues],
                                 [IssueStatus.RESOLVED, IssueStatus.OPEN])
                self.assertEqual([i.history[-1].disposition for i in result.issues],
                                 ["resolved", "persistent"])
                accepted = result.reviews[-1]
                self.assertIs(accepted.review, review)
                self.assertEqual(accepted.review.blocking_issues, findings)
                self.assertEqual(accepted.review.issue_checks, checks)
                self.assertEqual(result.reviews[0].review, first_review)
                self.assertEqual(result.reviews[0].review.blocking_issues, (A, B))
                b001, b002 = result.issues
                self.assertEqual((b001.history[-1].review_id, b001.history[-1].candidate_id), ("R2", "C2"))
                self.assertEqual(b001.history[-1].status, IssueStatus.RESOLVED)
                self.assertEqual(b001.history[-1].disposition, "resolved")
                self.assertEqual(b001.history[-1].refs, ("H1", "G2"))
                self.assertEqual(b001.history[-1].evidence, checks[0].evidence)
                self.assertEqual((b002.history[-1].review_id, b002.history[-1].candidate_id), ("R2", "C2"))
                self.assertEqual(b002.history[-1].reviewer, "task_reviewer")
                self.assertEqual(b002.history[-1].status, IssueStatus.OPEN)
                self.assertEqual(b002.history[-1].disposition, "persistent")
                self.assertEqual(b002.history[-1].refs, ("H1",))
                self.assertEqual(b002.history[-1].evidence, checks[1].evidence)
                self.assertEqual(result.pending.request, review.request)
                self.assertEqual([ref.id for ref in result.pending.request.evidence], ["H1", "G2"])
                raw_projection = compatibility_projection(result)
                self.assertEqual(raw_projection["verdict"], "MINOR_FIX")
                self.assertIsNone(raw_projection["downgraded_from"])
                self.assertEqual(raw_projection["blocking_issues"], [dict(asdict(B), id="B002")])
                self.assertEqual(raw_projection["nitpicks"], nitpicks)
                self.assertEqual(raw_projection["known_limitations"], known)
                projection = json.loads(json.dumps(raw_projection))
                self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B002"])
                self.assertEqual(projection["blocking_issues"][0]["message"], B.message)
                self.assertEqual(projection["blocking_issues"][0]["line"], B.line)
                self.assertEqual(projection["blocking_issues"][0]["suggested_fix"], B.suggested_fix)
                legacy = ReviewVerdict.from_dict(projection)
                self.assertEqual(legacy.verdict, VerdictKind.MINOR_FIX)
                self.assertEqual([item.suggested_fix for item in legacy.blocking_issues], [B.suggested_fix])
                self.assertEqual([item.message for item in legacy.blocking_issues], [B.message])
                self.assertEqual(legacy.nitpicks, nitpicks)
                self.assertEqual([item.message for item in legacy.known_limitations],
                                 [item["message"] for item in known])
                self.assertIs(apply_review(result, copy.deepcopy(review)), result)
                self.assertEqual((result.valid_rejects, result.repairs_used, result.revision), (2, 1, 2))
                with self.assertRaisesRegex(SchemaValidationError, "B002"):
                    apply_review(second, replace(review, verdict=VerdictKind.PASS))
