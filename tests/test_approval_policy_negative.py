"""Negative acceptance examples for criterion 6: scope-deferral safety on DeskPilot."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_ADAPTER,
    DESKPILOT_CASE,
    DESKPILOT_WORKBOOK,
    deskpilot_plan,
    events_of_kind,
    fixture_git,
    make_deskpilot_repo,
    stub_executor,
    stub_reviewer,
)
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import PlanDAG, RunStatus, TaskSpec, TaskStatus


_TASK = "M1-T05"
_DEPENDENT = "M1-T06"
_CASE = json.dumps({"worksheet_names": ["Summary"], "calculation_mode": "auto"}) + "\n"
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "The shared adapter ignores workbook calculation mode."}
_PASS = {"verdict": "PASS", "summary": "The case meets the JSON contract."}
_SCOPED_PASS = {
    **_PASS,
    "deferred_items": [
        {
            "criterion_ref": "2",
            "missing_behavior": "Reject a workbook with an unexpected calculation mode.",
            "suggested_paths": [DESKPILOT_ADAPTER],
            "verification_hint": "Use the manual calculation workbook with the case expecting auto mode.",
        },
    ],
}


class DeskPilotNegativeDeferralTests(unittest.IsolatedAsyncioTestCase):
    def start(self, plan: PlanDAG | None = None) -> str:
        # A run waiting for a human decision keeps its repository reserved.
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        baton = self.repo / ".baton"
        self.store = StateStore(baton / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(baton / "baton.toml"), self.store)

        plan_path = baton / "plan.json"
        plan_path.write_text(json.dumps((plan or deskpilot_plan()).to_dict()), encoding="utf-8")
        policy = resolve_launch_policy("overnight", "smart_guard", ())
        # These malformed deferrals target the original scope review envelope.
        run_id = self.engine.create_run(baton / "00_RFC.md", plan_path=plan_path, approval_policy=policy)
        return fx.legacy_sample(self.store, run_id)

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return events_of_kind(self.store, run_id, kind)

    def milestone_head(self, run_id: str) -> str:
        (milestone,) = self.store.get_milestones(run_id)
        return fixture_git(self.repo, "rev-parse", milestone["branch_name"])

    def assert_waiting_for_scope(self, run_id: str, status: RunStatus) -> None:
        self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.get_task(run_id, _TASK)["status"], TaskStatus.WAITING_HUMAN)
        self.assertEqual(self.milestone_head(run_id), self.store.get_run(run_id)["start_sha"])
        self.assertEqual(self.events(run_id, "scope_deferred"), [])
        self.assertEqual(self.events(run_id, "task_scope_review_requested"), [])
        amendment, = self.events(run_id, "plan_amendment_requested")
        self.assertEqual(amendment["task_id"], _TASK)
        self.assertEqual(amendment["payload"]["decision_kind"], "task_scope_amendment")
        self.reviewer.assert_awaited_once()
        self.milestone_reviewer.assert_not_awaited()

    async def execute(
        self,
        run_id: str,
        *verdicts: Mapping[str, object],
        builds: tuple[Mapping[str, str], ...] = ({DESKPILOT_CASE: _CASE},),
    ) -> RunStatus:
        self.worker = stub_executor(*builds)
        self.specialist = stub_executor({})
        self.reviewer = stub_reviewer(*verdicts)
        self.milestone_reviewer = stub_reviewer(_PASS)
        roles = {
            "bulk_worker": self.worker,
            "critical_executor": self.specialist,
            "micro_orchestrator": self.reviewer,
            "milestone_reviewer": self.milestone_reviewer,
        }
        start_sha = self.store.get_run(run_id)["start_sha"]

        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            if kwargs.get("task_id") == _TASK:
                self.assertEqual(
                    self.milestone_head(run_id), start_sha, f"Premature merge before {kwargs['artifact_key']}",
                )
            return await roles[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            status = await self.engine.execute_run(run_id)

        for reviewer in (self.reviewer, self.milestone_reviewer):
            for call in reviewer.await_args_list:
                prompt = call.kwargs["prompt"].casefold()
                artifact = call.kwargs["artifact_key"]
                self.assertNotIn("human project owner", prompt, artifact)
                self.assertNotIn("human owner decision: **approved**", prompt, artifact)
        self.assertEqual(self.events(run_id, "human_decision"), [])
        return status

    async def test_second_review_minor_fix_reworks_before_any_merge(self) -> None:
        run_id = self.start()
        minor_fix = {
            "verdict": "MINOR_FIX",
            "summary": "The case must declare the calculation mode.",
            "blocking_issues": [{"file": DESKPILOT_CASE, "message": "Missing calculation_mode"}],
        }
        status = await self.execute(
            run_id, _AMENDMENT, minor_fix, _PASS,
            builds=({DESKPILOT_CASE: '{"worksheet_names": ["Summary"]}\n'}, {DESKPILOT_CASE: _CASE}),
        )
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.worker.await_count, 2)
        self.specialist.assert_not_awaited()
        self.assertEqual(self.reviewer.await_count, 3)
        self.assertIn("Missing calculation_mode", self.worker.await_args_list[1].kwargs["prompt"])
        task = self.store.get_task(run_id, _TASK)
        self.assertEqual((task["status"], task["review_reject_count"]), (TaskStatus.PASSED, 1))
        self.assertEqual(self.events(run_id, "scope_deferred"), [])

        policy, = self.events(run_id, "approval_policy_updated")
        scope_review, = self.events(run_id, "task_scope_review_requested")
        first_gate, rework_gate = [event for event in self.events(run_id, "gate_receipt") if event["task_id"] == _TASK]
        self.assertEqual((first_gate["payload"]["exit_code"], rework_gate["payload"]["exit_code"]), (0, 0))
        self.assertEqual(scope_review["payload"], {
            "source": "policy", "policy_event_id": policy["id"], "candidate_sha": first_gate["payload"]["candidate_sha"],
        })
        self.assertNotEqual(first_gate["payload"]["candidate_sha"], rework_gate["payload"]["candidate_sha"])
        passed, = self.events(run_id, "task_passed")
        self.assertLess(first_gate["id"], scope_review["id"])
        self.assertLess(scope_review["id"], rework_gate["id"])
        self.assertLess(rework_gate["id"], passed["id"])

        first_prompt, second_prompt, rework_prompt = [
            call.kwargs["prompt"] for call in self.reviewer.await_args_list
        ]
        self.assertNotIn("project approval policy", first_prompt)
        self.assertNotIn("project approval policy", rework_prompt)
        self.assertIn("project approval policy v1", second_prompt)
        self.assertIn(f"policy_event_id={policy['id']}", second_prompt)
        self.assertIn("deferred_items", second_prompt)

        commit_sha = self.milestone_head(run_id)
        self.assertEqual(fixture_git(self.repo, "show", f"{commit_sha}:{DESKPILOT_CASE}"), _CASE.strip())

    async def test_failed_or_skipped_verify_gate_blocks_scope_deferral(self) -> None:
        for outcome, case in (("nonzero", "{\n"), ("skipped", _CASE)):
            with self.subTest(gate=outcome):
                plan = deskpilot_plan()
                task = plan.milestones[0].tasks[0]
                # Let the reviewer see the failed gate after exhausting gate recovery.
                task.max_self_heal = 0
                task.escalate_role = task.assignee_role
                if outcome == "skipped":
                    # The gate runner filters blank commands and emits no receipt.
                    task.verify_cmd = "  "

                run_id = self.start(plan)
                status = await self.execute(run_id, _AMENDMENT, _SCOPED_PASS, builds=({DESKPILOT_CASE: case},))
                self.assert_waiting_for_scope(run_id, status)
                receipts = self.events(run_id, "gate_receipt")
                if outcome == "nonzero":
                    receipt, = receipts
                    self.assertNotEqual(receipt["payload"]["exit_code"], 0)
                    self.assertIn("JSONDecodeError", receipt["payload"]["output_tail"])
                else:
                    self.assertEqual(receipts, [])

    async def test_non_leaf_amendment_waits_without_dispatching_dependent(self) -> None:
        plan = deskpilot_plan()
        plan.milestones[0].tasks.append(TaskSpec(
            _DEPENDENT, "Verify the workbook case with the shared adapter",
            depends_on=[_TASK], assignee_role="critical_executor",
            verify_cmd=f'"{sys.executable}" -m scripts.verify_workbook {DESKPILOT_WORKBOOK} {DESKPILOT_CASE}',
        ))
        run_id = self.start(plan)
        self.assert_waiting_for_scope(run_id, await self.execute(run_id, _AMENDMENT, _SCOPED_PASS))
        receipt, = self.events(run_id, "gate_receipt")
        self.assertEqual(receipt["task_id"], _TASK)
        self.assertEqual(receipt["payload"]["exit_code"], 0)
        self.specialist.assert_not_awaited()
        dependent = self.store.get_task(run_id, _DEPENDENT)
        self.assertEqual((dependent["status"], dependent["attempts"]), (TaskStatus.PENDING, 0))
        self.assertEqual([event["task_id"] for event in self.events(run_id, "task_allocated")], [_TASK])

    async def test_leaf_amendment_waits_when_its_milestone_has_no_mechanical_gate(self) -> None:
        for gate_commands in ([], ["  "]):
            with self.subTest(gate_commands=gate_commands):
                plan = deskpilot_plan()
                plan.milestones[0].gate_commands = gate_commands
                run_id = self.start(plan)

                status = await self.execute(run_id, _AMENDMENT, _SCOPED_PASS)

                self.assert_waiting_for_scope(run_id, status)
                receipt, = self.events(run_id, "gate_receipt")
                self.assertEqual((receipt["task_id"], receipt["payload"]["exit_code"]), (_TASK, 0))
                amendment, = self.events(run_id, "plan_amendment_requested")
                self.assertIn("mechanical gate", amendment["message"])
                self.specialist.assert_not_awaited()
                self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])

    async def test_milestone_without_deferrals_skips_the_round_zero_integration(self) -> None:
        run_id = self.start()
        status = await self.execute(run_id, _PASS)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.specialist.assert_not_awaited()
        self.reviewer.assert_awaited_once()
        self.milestone_reviewer.assert_awaited_once()
        self.assertEqual(self.events(run_id, "scope_deferred"), [])
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])
        self.assertEqual(self.events(run_id, "scope_deferred_fix_finished"), [])
        milestone, = self.store.get_milestones(run_id)
        self.assertEqual(milestone["status"], TaskStatus.PASSED)
        receipt, = [
            event for event in self.events(run_id, "gate_receipt")
            if event["payload"]["scope"] == "milestone"
        ]
        self.assertEqual(receipt["payload"]["exit_code"], 0)
