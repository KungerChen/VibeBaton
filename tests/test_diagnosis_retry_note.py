"""Phase 20 Golden Example: read milestone retry notes and guards from recorded events."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.test_diagnosis_milestone_facts import MilestoneEvent, build_milestone_failure
from vibebaton import diagnosis
from vibebaton.schemas import RunStatus, TaskStatus


class MilestoneRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        repo = Path(self.enterContext(TemporaryDirectory()))
        run = build_milestone_failure(
            repo,
            milestone_id="M2",
            passed_milestone_ids=("M9", "M4"),
            current_events=(
                MilestoneEvent(
                    diagnosis.STARTED,
                    actor=diagnosis.ROLE,
                    payload={"diagnosis_id": "diagnosis_1", "failure_epoch": 0, "target": "test:diagnosis-model"},
                ),
            ),
        )
        self.store = run.store
        self.run_id = run.run_id

    def test_plain_retry_records_failed_milestones_in_plan_order_before_reset(self) -> None:
        self.store.update_milestone(self.run_id, "M9", TaskStatus.FAILED)

        retried = self.store.retry_failed_run(self.run_id)

        self.assertEqual(retried, [])
        [event] = [e for e in self.store.get_events(self.run_id, limit=-1) if e["kind"] == "failure_retried"]
        self.assertEqual(json.loads(event["payload_json"]), {"task_ids": [], "milestone_ids": ["M9", "M2"]})
        self.assertEqual(
            [(m["id"], m["status"]) for m in self.store.get_milestones(self.run_id)],
            [("M9", "PENDING"), ("M4", "PASSED"), ("M2", "PENDING")],
        )

    def test_milestone_note_has_the_complete_section_and_diagnosis_attribution(self) -> None:
        self.store.retry_failed_run(
            self.run_id,
            note="  Restore the pending handoff.  ",
            note_source="diagnosis",
            diagnosis_id="diagnosis_1",
        )
        events = self.store.get_events(self.run_id, limit=-1)

        self.assertEqual(
            diagnosis.milestone_retry_note(events, "M2"),
            "## Retry Note\n"
            "A failure diagnosis by test:diagnosis-model, forwarded by the project owner when retrying.\n\n"
            "Restore the pending handoff.\n\n",
        )

    def test_latest_retry_must_match_without_falling_back_to_an_earlier_note(self) -> None:
        self.store.retry_failed_run(self.run_id, note="Earlier note.")
        payload = {"task_ids": [], "milestone_ids": ["M2"], "note": "New note."}
        cases = {
            "blank note": {**payload, "note": " \n "},
            "another milestone": {**payload, "milestone_ids": ["M4"]},
            "task-level retry": {**payload, "task_ids": ["M2-T1"]},
            "missing task IDs": {"milestone_ids": ["M2"], "note": "New note."},
            "legacy retry": {"task_ids": [], "note": "New note."},
        }
        for name, retry in cases.items():
            with self.subTest(name=name):
                self.store.log_event(self.run_id, "failure_retried", actor="human", payload=retry)
                events = self.store.get_events(self.run_id, limit=-1)
                self.assertEqual(diagnosis.milestone_retry_note(events, "M2"), "")

    def test_auto_apply_blocks_a_repeated_milestone_failure(self) -> None:
        self.store.retry_failed_run(self.run_id, actor="engine", source="auto_apply")
        self.store.update_milestone(self.run_id, "M2", TaskStatus.FAILED)
        self.store.update_run_status(self.run_id, RunStatus.FAILED)

        self.assertEqual(
            diagnosis.auto_apply_plan(self.store, self.run_id, None),
            (None, "repeat_after_auto_apply"),
        )

        self.store.update_milestone(self.run_id, "M2", TaskStatus.PASSED)
        self.store.update_milestone(self.run_id, "M4", TaskStatus.FAILED)
        self.assertEqual(diagnosis.auto_apply_plan(self.store, self.run_id, None), (None, "no_diagnosis"))

    def test_task_level_auto_apply_still_uses_task_ids(self) -> None:
        self.store.update_task(self.run_id, "M2-T1", status=TaskStatus.FAILED)
        self.store.retry_failed_run(self.run_id, actor="engine", source="auto_apply")
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        self.store.update_milestone(self.run_id, "M2", TaskStatus.FAILED)

        self.assertEqual(diagnosis.auto_apply_plan(self.store, self.run_id, None), (None, "no_diagnosis"))

        self.store.update_task(self.run_id, "M2-T1", status=TaskStatus.FAILED)
        self.assertEqual(
            diagnosis.auto_apply_plan(self.store, self.run_id, None),
            (None, "repeat_after_auto_apply"),
        )


if __name__ == "__main__":
    unittest.main()
