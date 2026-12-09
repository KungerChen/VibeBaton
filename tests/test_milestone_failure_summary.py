"""Milestone failure summaries name the direct cause from the current failure epoch.

    milestone_failure_summary(events, milestone_id) reads the milestone's last fix error,
    review rejection, or gate failure after the latest ``failure_retried``; without evidence
    it keeps ``Milestone <id> failed.``
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.lineage_fixtures import LineageFixture
from vibebaton.config import HotReloadConfig
from vibebaton.engine import OrchestrationEngine, milestone_failure_summary
from vibebaton.schemas import RunStatus


def event(
    event_id: int,
    kind: str,
    *,
    milestone_id: str | None = "M1",
    message: str = "",
    payload: dict | None = None,
) -> dict:
    return {
        "id": event_id, "kind": kind, "milestone_id": milestone_id,
        "message": message, "payload_json": json.dumps(payload or {}, ensure_ascii=False),
    }


class MilestoneFailureSummaryTests(unittest.TestCase):
    def test_stalled_repair_names_the_round(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 2}),
            event(2, "milestone_fix_error", message="Milestone remediation CLI failed (stalled): idle"),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 2 stalled.",
        )

    def test_timed_out_repair_names_the_round(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 1}),
            event(2, "milestone_fix_error", message="Milestone remediation CLI failed (timeout): 900s"),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 1 timed out.",
        )

    def test_a_later_voided_round_does_not_own_the_timeout(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 1}),
            event(2, "milestone_fix_error", message="Milestone remediation CLI failed (timeout): 900s"),
            event(3, "milestone_fix_round", payload={"round": 2}),
            event(4, "milestone_fix_round_voided", payload={"round": 2}),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 1 timed out.",
        )

    def test_scope_deferral_error_names_round_zero(self) -> None:
        events = [
            event(1, "scope_deferred_fix_started", payload={"round": 0}),
            event(2, "milestone_fix_round", milestone_id="M2", payload={"round": 1}),
            event(3, "milestone_fix_error", message="Milestone scope deferral integration CLI failed (stalled): idle"),
            event(4, "milestone_fix_round", payload={"round": 1}),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 0 stalled.",
        )

    def test_other_repair_status_names_the_status(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 3}),
            event(2, "milestone_fix_error", message="Milestone remediation CLI failed (crashed): no output"),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 3 failed (crashed).",
        )

    def test_repair_error_without_a_status_says_error(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 3}),
            event(2, "milestone_fix_error", message="The repair worker returned no output."),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 3 failed (error).",
        )

    def test_review_rejection_counts_non_voided_repair_rounds(self) -> None:
        events = [
            event(1, "milestone_fix_round", payload={"round": 1}),
            event(2, "milestone_fix_applied", payload={"round": 1}),
            event(3, "milestone_fix_round", payload={"round": 2}),
            event(4, "milestone_fix_applied", payload={"round": 2}),
            event(5, "milestone_fix_round", payload={"round": 3}),
            event(6, "milestone_fix_round_voided", payload={"round": 3}),
            event(7, "milestone_rejected", message="The acceptance check still fails."),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: the review rejected it after 2 repair round(s).",
        )

    def test_gate_failure_names_the_gates(self) -> None:
        events = [event(1, "milestone_gate_failed", message="pytest exited with code 1")]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: milestone gates failed.",
        )

    def test_a_task_failure_keeps_the_generic_wording(self) -> None:
        cases = {
            "no_events": [],
            "unrelated_evidence": [event(1, "task_failed", message="The build task failed.")],
            "another_milestone": [
                event(1, "milestone_gate_failed", milestone_id="M2", message="pytest exited with code 1"),
            ],
        }
        for name, events in cases.items():
            with self.subTest(case=name):
                self.assertEqual(milestone_failure_summary(events, "M1"), "Milestone M1 failed.")

    def test_evidence_before_the_last_retry_is_ignored(self) -> None:
        events = [
            event(1, "milestone_rejected", message="An earlier review rejected the old candidate."),
            event(2, "milestone_fix_round", payload={"round": 1}),
            event(3, "milestone_fix_error", message="Milestone remediation CLI failed (stalled): old round"),
            event(4, "failure_retried"),
            event(5, "milestone_fix_round", payload={"round": 1}),
            event(6, "milestone_fix_error", message="Milestone remediation CLI failed (timeout): 900s"),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 1 timed out.",
        )

    def test_the_last_cause_wins(self) -> None:
        events = [
            event(1, "milestone_gate_failed", message="pytest exited with code 1"),
            event(2, "milestone_fix_round", payload={"round": 1}),
            event(3, "milestone_fix_error", message="Milestone remediation CLI failed (error): no output"),
        ]
        self.assertEqual(
            milestone_failure_summary(events, "M1"),
            "Milestone M1 failed: repair round 1 failed (error).",
        )


PLAN = {
    "rfc_version": "v1",
    "complexity_tier": "S",
    "summary": "Summary fixture",
    "milestones": [{
        "id": "M1",
        "title": "Summary fixture",
        "gate_commands": [],
        "tasks": [{
            "id": "T1",
            "title": "Write a greeting",
            "tier": "critical",
            "assignee_role": "critical_executor",
            "reviewer_role": None,
            "depends_on": [],
            "allowed_paths": ["greeting.txt"],
            "verify_cmd": None,
        }],
    }],
}


class MilestoneFailureSummaryEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_engine_records_the_summary_it_reports(self) -> None:
        fixture = self.enterContext(LineageFixture())
        rfc = fixture.root / "rfc.md"
        rfc.write_text("# Greeting\n\n## Acceptance Criteria\n\n1. Write a greeting.\n", encoding="utf-8")
        plan = fixture.root / "plan.json"
        plan.write_text(json.dumps(PLAN), encoding="utf-8")
        config = fixture.root / "config.json"
        config.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"fake": {"command": [sys.executable, "-c", "pass"]}},
            "roles": {
                "critical_executor": {"provider": "fake", "model": "fake-model"},
                "milestone_reviewer": {"provider": "fake", "model": "fake-model"},
            },
        }), encoding="utf-8")
        store = fixture.open_db()
        engine = OrchestrationEngine(fixture.repo, HotReloadConfig(config), store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        run_id = engine.create_run(rfc, plan_path=plan)
        store.log_event(
            run_id, "milestone_fix_error", milestone_id="M1",
            message="Milestone remediation CLI failed (stalled): old round",
        )
        store.log_event(run_id, "failure_retried", actor="human")
        store.log_event(run_id, "milestone_fix_round", milestone_id="M1", payload={"round": 2})
        store.log_event(
            run_id, "milestone_fix_error", milestone_id="M1",
            message="Milestone remediation CLI failed (timeout): exceeded 900 seconds",
        )

        with patch.object(engine, "_execute_milestone", new=AsyncMock(return_value=False)), patch.object(
            engine, "_after_run_failed", new=AsyncMock(return_value=None),
        ):
            status = await engine.execute_run(run_id)

        run = store.get_run(run_id)
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual(run["status"], RunStatus.FAILED.value)
        self.assertEqual(run["summary"], "Milestone M1 failed: repair round 2 timed out.")
        attention = next(
            item for item in store.get_events(run_id, limit=-1)
            if item["kind"] == "human_attention_required"
        )
        self.assertEqual(attention["message"], run["summary"])


if __name__ == "__main__":
    unittest.main()
