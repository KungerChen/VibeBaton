"""Acceptance examples for the interstitial milestone signoff gate."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_CASE,
    events_of_kind,
    fixture_git,
    make_deskpilot_repo,
    stub_executor,
    stub_reviewer,
)
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


_PASS = {"verdict": "PASS", "summary": "The checked requirements are satisfied."}
_SECOND_CASE = "tests/cases/ooxml_workbook_second.json"
_FIRST_CONTENT = '{"worksheet_names": ["Summary"], "calculation_mode": "auto"}'
_SECOND_CONTENT = '{"worksheet_names": ["Summary"], "calculation_mode": "manual"}'


def _case_milestone(milestone_id: str, case_path: str) -> MilestoneSpec:
    verify_cmd = f'"{sys.executable}" scripts/verify_json.py {case_path}'
    task = TaskSpec(
        f"{milestone_id}-T01", "Add the workbook case", allowed_paths=[case_path],
        acceptance_criteria=["The workbook case parses as JSON."], verify_cmd=verify_cmd,
    )
    return MilestoneSpec(milestone_id, "Verify the workbook case", tasks=[task], gate_commands=[verify_cmd])


class MilestoneSignoffTests(unittest.IsolatedAsyncioTestCase):
    def open_engine(self) -> None:
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(
            self.repo, HotReloadConfig(self.repo / ".baton" / "baton.toml"), self.store,
        )

    def start(self, preset: str) -> str:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        self.open_engine()
        self.worker = stub_executor({DESKPILOT_CASE: _FIRST_CONTENT}, {_SECOND_CASE: _SECOND_CONTENT})
        self.roles = {
            "bulk_worker": self.worker,
            "micro_orchestrator": stub_reviewer(_PASS, _PASS),
            "milestone_reviewer": stub_reviewer(_PASS, _PASS),
        }
        plan = PlanDAG("v1", "M", [_case_milestone("M1", DESKPILOT_CASE), _case_milestone("M2", _SECOND_CASE)])
        plan_path = self.repo / ".baton" / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        # This signoff fixture stubs the pre-contract reviewer without a delivery receipt.
        run_id = self.engine.create_run(
            self.repo / ".baton" / "00_RFC.md", plan_path=plan_path,
            approval_policy=resolve_launch_policy("overnight", preset, ()),
        )
        return fx.legacy_sample(self.store, run_id)

    async def execute(self, run_id: str, *, resume: bool = False) -> RunStatus:
        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            return await self.roles[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            return await (self.engine.resume_run(run_id) if resume else self.engine.execute_run(run_id))

    async def test_step_by_step_signs_off_once_across_daemon_restart(self) -> None:
        run_id = self.start("step_by_step")

        self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)
        first, second = self.store.get_milestones(run_id)
        self.assertEqual((first["status"], second["status"]), (TaskStatus.PASSED, TaskStatus.PENDING))
        commit_sha = fixture_git(self.repo, "rev-parse", f"refs/heads/{first['branch_name']}")
        self.assertEqual(fixture_git(self.repo, "branch", "--list", second["branch_name"]), "")
        self.worker.assert_awaited_once()
        passed, = events_of_kind(self.store, run_id, "milestone_passed")
        waiting, = events_of_kind(self.store, run_id, "waiting_human_decision")
        self.assertEqual(passed["payload"]["commit_sha"], commit_sha)
        self.assertEqual((waiting["milestone_id"], waiting["task_id"]), ("M1", None))
        self.assertEqual(waiting["payload"]["decision_kind"], "milestone_signoff")
        self.assertEqual(waiting["payload"]["commit_sha"], commit_sha)
        self.assertLess(passed["id"], waiting["id"])

        self.store.record_human_decision(run_id, "approve", note="The first milestone is ready.")
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING)
        approved, = events_of_kind(self.store, run_id, "human_decision")
        recorded, = events_of_kind(self.store, run_id, "milestone_signoff_recorded")
        self.assertEqual((recorded["milestone_id"], recorded["task_id"]), ("M1", None))
        self.assertEqual(recorded["actor"], "human")
        self.assertEqual(recorded["payload"], waiting["payload"])
        self.assertLess(waiting["id"], approved["id"])
        self.assertLess(approved["id"], recorded["id"])
        self.assertEqual(fixture_git(self.repo, "branch", "--list", second["branch_name"]), "")

        self.open_engine()
        self.assertEqual(await self.execute(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.worker.await_count, 2)
        second_branch = second["branch_name"]
        self.assertEqual(fixture_git(self.repo, "show", f"{second_branch}:{DESKPILOT_CASE}"), _FIRST_CONTENT)
        self.assertEqual(fixture_git(self.repo, "show", f"{second_branch}:{_SECOND_CASE}"), _SECOND_CONTENT)
        _, last_passed = events_of_kind(self.store, run_id, "milestone_passed")
        ready, = events_of_kind(self.store, run_id, "ready_for_final_gate")
        self.assertEqual(last_passed["milestone_id"], "M2")
        self.assertLess(recorded["id"], last_passed["id"])
        self.assertLess(last_passed["id"], ready["id"])
        self.assertEqual(events_of_kind(self.store, run_id, "waiting_human_decision"), [waiting])
        self.assertEqual(events_of_kind(self.store, run_id, "milestone_signoff_recorded"), [recorded])

    async def test_restart_after_pass_recovers_the_pending_signoff(self) -> None:
        run_id = self.start("step_by_step")
        with patch.object(self.store, "wait_for_milestone_signoff", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.execute(run_id)
        passed, = events_of_kind(self.store, run_id, "milestone_passed")
        self.assertEqual(events_of_kind(self.store, run_id, "waiting_human_decision"), [])

        self.open_engine()
        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.WAITING_HUMAN)
        waiting, = events_of_kind(self.store, run_id, "waiting_human_decision")
        self.assertEqual(waiting["payload"]["commit_sha"], passed["payload"]["commit_sha"])
        with self.assertRaisesRegex(ActiveRunError, "requires milestone signoff"):
            await self.execute(run_id, resume=True)
        with self.assertRaisesRegex(ValueError, "run-level decision"):
            self.store.record_human_decision(run_id, "approve", task_id="M1-T01")
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(events_of_kind(self.store, run_id, "waiting_human_decision"), [waiting])
        self.assertEqual(events_of_kind(self.store, run_id, "milestone_signoff_recorded"), [])
        self.worker.assert_awaited_once()

    async def test_presets_without_signoff_go_straight_to_final_gate(self) -> None:
        for preset in ("smart_guard", "final_gate_only"):
            with self.subTest(preset=preset):
                run_id = self.start(preset)
                self.assertEqual(await self.execute(run_id), RunStatus.READY_FOR_FINAL_GATE)
                self.assertEqual(self.worker.await_count, 2)
                self.assertEqual(events_of_kind(self.store, run_id, "waiting_human_decision"), [])
                self.assertEqual(events_of_kind(self.store, run_id, "milestone_signoff_recorded"), [])


if __name__ == "__main__":
    unittest.main()
