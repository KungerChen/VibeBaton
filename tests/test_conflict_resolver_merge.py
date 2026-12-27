"""Conflict resolver failure-path full-pipeline tests."""

from __future__ import annotations

import asyncio
import json

from tests._conflict_resolver_support import ConflictResolverCase
from vibebaton.schemas import RunStatus, TaskStatus


class TestConflictResolverMerge(ConflictResolverCase):
    def test_remaining_markers_exhaust_attempts_and_wait_for_human(self) -> None:
        status = asyncio.run(self.execute_pipeline(leave_markers=True))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        self.assertCountEqual([task["status"] for task in self.store.get_tasks(self.run_id)], [
            TaskStatus.PASSED, TaskStatus.WAITING_HUMAN,
        ])
        self.assertEqual(len(self.resolver_calls), 2)
        self.assertEqual(self.merge_gate_calls, [])
        self.assertEqual(self.merge_receipts(), [])
        detected, failed = self.conflict_events()
        self.assertEqual(detected[0], "merge_conflict_detected")
        self.assertEqual(failed, ("merge_conflict_failed", {
            "conflicted_files": ["features.txt"], "reason": "resolution attempts exhausted",
        }))
        self.assert_conflict_stopped_before_commit()

    def test_disabled_auto_resolution_opens_typed_conflict_with_final_gate_only(self) -> None:
        status = asyncio.run(self.execute_pipeline(auto_resolve=False, approval_preset="final_gate_only"))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        run = self.store.get_run(self.run_id)
        self.assertEqual(run["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(self.store.effective_approval_policy(self.run_id).gates, ("final_merge",))
        tasks = self.store.get_tasks(self.run_id)
        waiting_task, = [task for task in tasks if task["status"] == TaskStatus.WAITING_HUMAN]
        passed_task, = [task for task in tasks if task["status"] == TaskStatus.PASSED]

        decision, = self.store.list_open_decisions(self.run_id)
        self.assertEqual(decision["decision_kind"], "merge_conflict")
        self.assertEqual(decision["milestone_id"], "M1")
        self.assertEqual(decision["task_id"], waiting_task["id"])
        self.assertEqual(
            self.git("show", f"{decision['candidate_sha']}:features.txt"), self.task_edits[waiting_task["id"]],
        )

        events = self.store.get_events(self.run_id)
        waiting_event, = [event for event in events if event["kind"] == "waiting_human_decision"]
        self.assertTrue(decision["decision_id"])
        self.assertEqual(json.loads(waiting_event["payload_json"]), decision)
        self.assertIn("features.txt", waiting_event["message"])
        self.assertEqual(self.resolver_calls, [])
        self.assertEqual(self.merge_gate_calls, [])
        self.assertEqual(self.merge_receipts(), [])
        self.assertEqual(self.conflict_events(), [])
        self.assertEqual(self.git("show", f"{self.milestone_branch}:features.txt"), self.task_edits[passed_task["id"]])
        self.assert_conflict_stopped_before_commit()
