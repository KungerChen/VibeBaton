"""Phase 32 version isolation and legacy compatibility matrix without persistence."""
from __future__ import annotations

import copy
import json
import unittest
from dataclasses import asdict, replace

from tests.repair_fixtures import (
    A, B, LEGACY_RUN, SUGGESTION, TASK, UNKNOWN_RUN, V1_RUN,
    awaiting_review, candidate, followup_review, initial_review,
)
from vibebaton.review_repair import (
    Candidate, Contract, NodeKey, NodeState, apply_review, compatibility_projection,
    require_contract, select_contract,
)
from vibebaton.schemas import ReviewVerdict, SchemaValidationError, VerdictKind


class RepairVersionTests(unittest.TestCase):
    def test_selection_matrix_for_legacy_normal_lineage_and_unknown(self):
        lineage_v1 = {"run_id": "v1-child", "repair_contract": 1, "parent_run_id": "legacy"}
        lineage_legacy = {"run_id": "legacy-child", "parent_run_id": "v1"}
        samples = (
            ("legacy unmarked", LEGACY_RUN, Contract.LEGACY),
            ("legacy child of v1", lineage_legacy, Contract.LEGACY),
            ("v1 normal", V1_RUN, Contract.V1),
            ("v1 lineage", lineage_v1, Contract.V1),
        )
        for name, event, expected in samples:
            with self.subTest(case=name):
                before = copy.deepcopy(event)
                for _ in range(2):
                    self.assertEqual(select_contract(event), expected)
                    self.assertEqual(require_contract(event), expected)
                self.assertEqual(event, before)
        self.assertEqual(require_contract(V1_RUN, has_state=True), Contract.V1)
        self.assertEqual(require_contract(lineage_v1, has_state=True), Contract.V1)
        unknowns = (
            UNKNOWN_RUN,
            *({"run_id": "future", "repair_contract": value}
              for value in (None, False, True, 1.0, "1", 0, -1)),
        )
        for event in unknowns:
            with self.subTest(repair_contract=event["repair_contract"]):
                before = copy.deepcopy(event)
                self.assertEqual(select_contract(event), Contract.UNKNOWN)
                self.assertEqual(select_contract(event, has_state=True), Contract.UNKNOWN)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    require_contract(event)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    require_contract(event, has_state=True)
                self.assertEqual(event, before)

    def test_state_without_version_record_is_inconsistent_and_stops(self):
        state = awaiting_review()
        payload = json.loads(json.dumps(asdict(state)))
        self.assertEqual(payload["repair_contract"], 1)
        self.assertEqual(require_contract(payload, has_state=True), Contract.V1)
        for name, event in (("legacy", LEGACY_RUN),
                            ("legacy lineage", {"run_id": "legacy-child", "parent_run_id": "v1"})):
            with self.subTest(case=name):
                self.assertEqual(select_contract(event, has_state=True), Contract.INCONSISTENT)
                with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
                    require_contract(event, has_state=True)
        without_marker = {key: value for key, value in payload.items() if key != "repair_contract"}
        self.assertEqual(select_contract(without_marker, has_state=True), Contract.INCONSISTENT)
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            require_contract(without_marker, has_state=True)
        for marker in (None, False, True, 1.0, "1", 0, 2):
            with self.subTest(marker=marker):
                with self.assertRaises(SchemaValidationError):
                    replace(state, repair_contract=marker)
                with self.assertRaises(SchemaValidationError):
                    replace(state.candidate, repair_contract=marker)
                with self.assertRaises(SchemaValidationError):
                    Candidate(TASK, 0, "C9", "0" * 40, "9" * 40, "a" * 40, repair_contract=marker)

    def test_same_samples_resolve_independently_per_version(self):
        legacy_payload = {
            "target_id": TASK.target_id,
            "reviewer": "task_reviewer",
            "verdict": "MINOR_FIX",
            "summary": "Only a suggestion",
            "blocking_issues": [asdict(SUGGESTION)],
        }
        legacy_before = copy.deepcopy(legacy_payload)
        old = ReviewVerdict.from_dict(legacy_payload)
        self.assertEqual(old.verdict, VerdictKind.PASS)
        self.assertEqual(old.nitpicks, [SUGGESTION.message])
        self.assertEqual(legacy_payload, legacy_before)

        start = awaiting_review()
        second = awaiting_review(2, apply_review(start, initial_review(start)))
        result = apply_review(second, followup_review(second, (SUGGESTION,)))
        projection = compatibility_projection(result)
        self.assertEqual(projection["verdict"], "MINOR_FIX")
        self.assertEqual([item["id"] for item in projection["blocking_issues"]], ["B002"])
        self.assertEqual([item["message"] for item in projection["blocking_issues"]], [B.message])
        self.assertEqual(projection["nitpicks"], [SUGGESTION.message])
        self.assertEqual(legacy_payload, legacy_before)
        legacy_view = ReviewVerdict.from_dict(json.loads(json.dumps(projection)))
        self.assertEqual(legacy_view.verdict, VerdictKind.MINOR_FIX)
        self.assertEqual([item.message for item in legacy_view.blocking_issues], [B.message])
        self.assertEqual(legacy_view.nitpicks, [SUGGESTION.message])

    def test_legacy_review_dict_is_not_rewritten_with_new_fields(self):
        legacy_payload = {
            "target_id": TASK.target_id,
            "reviewer": "task_reviewer",
            "verdict": "MINOR_FIX",
            "summary": "A and B are overwritten",
            "blocking_issues": [asdict(A), asdict(B)],
        }
        before = copy.deepcopy(legacy_payload)
        first = ReviewVerdict.from_dict(legacy_payload)
        second = ReviewVerdict.from_dict(legacy_payload)
        self.assertEqual(first, second)
        self.assertEqual(legacy_payload, before)
        self.assertEqual([item.message for item in first.blocking_issues], [A.message, B.message])
        self.assertEqual([item.suggested_fix for item in first.blocking_issues],
                         [A.suggested_fix, B.suggested_fix])
        old_dict = first.to_dict()
        for field in ("id", "tier", "issue_checks", "delta_result", "artifact_key"):
            self.assertNotIn(field, old_dict)
            self.assertNotIn(field, old_dict["blocking_issues"][0])
        state = awaiting_review()
        applied = apply_review(state, initial_review(state))
        serialized = json.loads(json.dumps(asdict(applied)))
        self.assertEqual([issue["id"] for issue in serialized["issues"]], ["B001", "B002"])
        self.assertEqual(legacy_payload, before)

    def test_missing_summary_and_candidate_digest_are_rejected(self):
        state = awaiting_review()
        review = initial_review(state)
        before = copy.deepcopy(state)
        for summary in ("", "   ", "\n\t"):
            with self.subTest(summary=summary):
                with self.assertRaisesRegex(SchemaValidationError, "summary"):
                    apply_review(state, replace(review, summary=summary))
        with self.assertRaisesRegex(SchemaValidationError, "summary"):
            apply_review(state, replace(review, verdict="MINOR_FIX"))
        self.assertEqual(state, before)
        for field in ("candidate_id", "base_sha", "candidate_sha", "tree_sha"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(SchemaValidationError, "candidate binding"):
                    replace(state.candidate, **{field: " "})
        with self.assertRaisesRegex(SchemaValidationError, "gate suite"):
            replace(state.gate_suite, gate_suite_id=" ")
        with self.assertRaisesRegex(SchemaValidationError, "gate receipts"):
            replace(state.gate_suite, receipt_ids=("G1", " "))
        self.assertEqual(state, before)

    def test_same_issue_ids_do_not_cross_run_kind_or_target(self):
        original = awaiting_review()
        original_before = copy.deepcopy(original)
        baseline = apply_review(original, initial_review(original))
        self.assertEqual([issue.id for issue in baseline.issues], ["B001", "B002"])
        variants = (
            ("run", NodeKey("other", "task", TASK.target_id)),
            ("node_kind", NodeKey(TASK.run_id, "milestone", TASK.target_id)),
            ("target", NodeKey(TASK.run_id, "task", "M1-T06")),
        )
        for index, (label, node) in enumerate(variants, 2):
            with self.subTest(case=label):
                state = awaiting_review(index, node=node)
                before = copy.deepcopy(state)
                self.assertEqual((state.candidate.node, state.candidate.cycle), (node, 0))
                with self.assertRaisesRegex(SchemaValidationError, "Stale or unexpected review request"):
                    apply_review(state, initial_review(original))
                self.assertEqual(state, before)
                with self.assertRaises(SchemaValidationError):
                    replace(state, gate_suite=original.gate_suite)
                with self.assertRaises(SchemaValidationError):
                    replace(state, pending=original.pending)
                with self.assertRaises(SchemaValidationError):
                    NodeState(node, 0, 2, candidate(index, TASK))
                applied = apply_review(state, initial_review(state))
                self.assertEqual([issue.id for issue in applied.issues], ["B001", "B002"])
                self.assertEqual(applied.issues[0].first_review_id, f"R{index}")
                self.assertEqual(applied.candidate.node, node)
                self.assertEqual(state, before)
        self.assertEqual(original, original_before)

    def test_cycle_change_does_not_reuse_candidates_or_reviews(self):
        cycle0 = awaiting_review()
        cycle1 = awaiting_review(1, NodeState(TASK, 1, 2, candidate(1, cycle=1)))
        self.assertEqual((cycle0.cycle, cycle1.cycle), (0, 1))
        self.assertEqual((cycle0.candidate.cycle, cycle1.candidate.cycle), (0, 1))
        before = copy.deepcopy(cycle1)
        with self.assertRaisesRegex(SchemaValidationError, "Stale or unexpected review request"):
            apply_review(cycle1, initial_review(cycle0))
        self.assertEqual(cycle1, before)
        for swap in (
            {"candidate": candidate(2, cycle=0)},
            {"gate_suite": cycle0.gate_suite},
            {"pending": cycle0.pending},
        ):
            with self.subTest(swap=tuple(swap)):
                with self.assertRaises(SchemaValidationError):
                    replace(cycle1, **swap)
        applied0 = apply_review(cycle0, initial_review(cycle0))
        applied1 = apply_review(cycle1, initial_review(cycle1))
        self.assertEqual([issue.id for issue in applied0.issues], ["B001", "B002"])
        self.assertEqual([issue.id for issue in applied1.issues], ["B001", "B002"])
        self.assertEqual((applied0.candidate.cycle, applied1.candidate.cycle), (0, 1))
        self.assertEqual(applied0.issues[0].history[0].candidate_id, "C1")
        self.assertEqual(applied1.issues[0].history[0].candidate_id, "C1")

    def test_projection_repeated_reads_are_fresh_and_idempotent(self):
        state = awaiting_review()
        self.assertIsNone(compatibility_projection(state))
        self.assertIsNone(compatibility_projection(state))
        review = initial_review(state)
        first_state = apply_review(state, review)
        unchanged = copy.deepcopy(first_state)
        self.assertIs(apply_review(first_state, copy.deepcopy(review)), first_state)
        self.assertEqual(first_state, unchanged)
        first = compatibility_projection(first_state)
        second = compatibility_projection(first_state)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        self.assertIsNot(first["blocking_issues"], second["blocking_issues"])
        self.assertIsNot(first["blocking_issues"][0], second["blocking_issues"][0])
        self.assertEqual([item["id"] for item in first["blocking_issues"]], ["B001", "B002"])
        first["summary"] = "tampered"
        first["blocking_issues"][0]["message"] = "tampered"
        first["nitpicks"].append("tampered")
        self.assertEqual(compatibility_projection(first_state), second)
        self.assertEqual(second["summary"], review.summary)
        self.assertEqual(second["blocking_issues"][0]["message"], A.message)
        self.assertEqual(first_state, unchanged)
        self.assertEqual(json.loads(json.dumps(compatibility_projection(first_state))),
                         json.loads(json.dumps(second)))
