"""DeskPilot acceptance examples for daemon restart recovery of approval state."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from collections.abc import Awaitable, Callable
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
from vibebaton.schemas import RunStatus, TaskStatus


_MILESTONE = "M1"
_CASE = json.dumps({"worksheet_names": ["Summary"], "calculation_mode": "auto"}) + "\n"
_WORKBOOK_ARGS = ("-m", "scripts.verify_workbook", DESKPILOT_WORKBOOK, DESKPILOT_CASE)
_WORKBOOK_GATE = f'"{sys.executable}" {" ".join(_WORKBOOK_ARGS)}'
_PASS = {"verdict": "PASS", "summary": "The checked requirements are satisfied."}
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "The workbook-level assertion needs a correction."}
_MINOR_FIX = {"verdict": "MINOR_FIX", "summary": "Keep the adapter aligned with the workbook case."}
_MISSING_BEHAVIOR = "Reject a workbook with an unexpected calculation mode."
_VERIFICATION_HINT = "Use the manual calculation workbook with the case expecting auto mode."
_DEFERRED = {
    "criterion_ref": "2",
    "missing_behavior": _MISSING_BEHAVIOR,
    "suggested_paths": [DESKPILOT_ADAPTER],
    "verification_hint": _VERIFICATION_HINT,
}
_SCOPED_PASS = {**_PASS, "deferred_items": [_DEFERRED]}


class DeskPilotRestartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        self.config = self.repo / ".baton" / "baton.toml"
        self.open_engine()
        self.worker = stub_executor({DESKPILOT_CASE: _CASE})
        self.roles: dict[str, Callable[..., Awaitable[tuple[CLIResult, str]]]] = {
            "bulk_worker": self.worker,
            "micro_orchestrator": stub_reviewer(_AMENDMENT, _SCOPED_PASS),
        }

    def open_engine(self) -> None:
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)

    def start(self, *, quota: int) -> str:
        self.config.write_text(self.config.read_text(encoding="utf-8").replace(
            "[policies]\n", f"[policies]\nmax_review_rejects = {quota}\n",
        ), encoding="utf-8")
        plan = deskpilot_plan()
        milestone, = plan.milestones
        milestone.gate_commands = [_WORKBOOK_GATE]
        plan_path = self.repo / ".baton" / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        # Resume a pre-contract deferral with the original decision and round numbering.
        run_id = self.engine.create_run(
            self.repo / ".baton" / "00_RFC.md", plan_path=plan_path,
            approval_policy=resolve_launch_policy("overnight", "smart_guard", ()),
        )
        return fx.legacy_sample(self.store, run_id)

    async def execute(self, run_id: str, *, resume: bool = False) -> RunStatus:
        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            return await self.roles[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            return await (self.engine.resume_run(run_id) if resume else self.engine.execute_run(run_id))

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return events_of_kind(self.store, run_id, kind)

    def milestone(self, run_id: str) -> dict[str, Any]:
        row, = self.store.get_milestones(run_id)
        return row

    def adapter_fix(self) -> dict[str, str]:
        fixture = Path(__file__).parent / "fixtures" / "approval_policy" / "deskpilot" / "integration"
        return {DESKPILOT_ADAPTER: (fixture / "ooxml_adapter.py").read_text(encoding="utf-8")}

    async def test_open_deferral_survives_restart_without_a_duplicate_merge(self) -> None:
        run_id = self.start(quota=0)
        complete_task = self.store.complete_task

        def stop_after_task_commit(*args: Any, **kwargs: Any) -> None:
            # complete_task commits the task pass and scope_deferred together.
            complete_task(*args, **kwargs)
            execution.cancel()

        with patch.object(self.store, "complete_task", side_effect=stop_after_task_commit):
            execution = asyncio.create_task(self.execute(run_id))
            with self.assertRaises(asyncio.CancelledError):
                await execution

        deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)
        deferral_event, = self.events(run_id, "scope_deferred")
        task_passed, = self.events(run_id, "task_passed")
        self.assertEqual(deferral_event["payload"], deferred)
        milestone = self.milestone(run_id)
        self.assertEqual(milestone["status"], TaskStatus.RUNNING)
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])
        branch = milestone["branch_name"]
        task_sha = fixture_git(self.repo, "rev-parse", branch)
        self.assertEqual(task_sha, deferred["commit_sha"])
        base_sha = self.store.get_run(run_id)["start_sha"]

        self.open_engine()
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [deferred])
        deferral_ids = [deferred["deferral_id"]]
        specialist = stub_executor(self.adapter_fix())
        self.roles.update(
            critical_executor=specialist,
            milestone_reviewer=stub_reviewer({**_PASS, "resolved_deferral_ids": deferral_ids}),
        )
        status = await self.execute(run_id, resume=True)

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.worker.assert_awaited_once()
        specialist.assert_awaited_once()
        # The engine runs the gates on the result; the fix call must not spend its time on the full suite too.
        prompt = specialist.await_args.kwargs["prompt"]
        self.assertIn("Do not run the full suite", prompt)
        self.assertNotIn("run the gates", prompt)
        self.assertEqual(self.events(run_id, "task_passed"), [task_passed])
        self.assertEqual(self.events(run_id, "scope_deferred"), [deferral_event])
        started, = self.events(run_id, "scope_deferred_fix_started")
        finished, = self.events(run_id, "scope_deferred_fix_finished")
        self.assertEqual(started["payload"], {"round": 0, "deferral_ids": deferral_ids})
        self.assertEqual(finished["payload"], {**started["payload"], "status": "applied"})
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [])
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [])
        self.assertEqual(self.milestone(run_id)["status"], TaskStatus.PASSED)
        resolved, = self.events(run_id, "scope_deferred_resolved")
        passed, = self.events(run_id, "milestone_passed")
        self.assertLess(resolved["id"], passed["id"])
        integrated_sha = fixture_git(self.repo, "rev-parse", branch)
        self.assertEqual(resolved["payload"], {"deferral_ids": deferral_ids, "milestone_commit_sha": integrated_sha})
        self.assertEqual(
            fixture_git(self.repo, "rev-list", "--first-parent", f"{base_sha}..{branch}").splitlines(),
            [integrated_sha, task_sha],
        )
        run_branch = self.engine.run_branch(run_id)
        self.assertEqual(
            fixture_git(self.repo, "rev-list", "--first-parent", f"{base_sha}..{run_branch}").splitlines(),
            [self.store.get_run(run_id)["result_sha"]],
        )

    async def test_restart_in_fix_round_one_resumes_the_counter_and_keeps_the_deferral_open(self) -> None:
        run_id = self.start(quota=1)
        specialist = stub_executor(self.adapter_fix())

        async def fix_then_interrupt(*, artifact_key: str, workdir: Path, **kwargs: object) -> tuple[CLIResult, str]:
            if artifact_key == f"milestone_{_MILESTONE}_fix_r0":
                return await specialist(workdir=workdir, **kwargs)
            self.assertEqual(artifact_key, f"milestone_{_MILESTONE}_fix_r1")
            (workdir / DESKPILOT_ADAPTER).write_text("# Unfinished adapter edit\n", encoding="utf-8")
            raise asyncio.CancelledError

        self.roles.update(critical_executor=fix_then_interrupt, milestone_reviewer=stub_reviewer(_MINOR_FIX))
        with self.assertRaises(asyncio.CancelledError):
            await self.execute(run_id)

        deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)
        charged, = self.events(run_id, "milestone_fix_round")
        self.assertEqual(charged["payload"], {"round": 1})
        milestone = self.milestone(run_id)
        self.assertEqual(milestone["status"], TaskStatus.RUNNING)
        self.assertEqual(self.events(run_id, "milestone_fix_applied"), [])
        started, = self.events(run_id, "scope_deferred_fix_started")
        finished, = self.events(run_id, "scope_deferred_fix_finished")
        self.assertEqual(finished["payload"]["status"], "applied")
        specialist.assert_awaited_once()
        branch = milestone["branch_name"]
        integrated_sha = fixture_git(self.repo, "rev-parse", branch)

        self.open_engine()
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [deferred])
        resumed_specialist = stub_executor({})
        reviewer = stub_reviewer(_PASS)
        self.roles.update(critical_executor=resumed_specialist, milestone_reviewer=reviewer)
        status = await self.execute(run_id, resume=True)

        self.assertEqual(status, RunStatus.FAILED, self.store.get_run(run_id)["summary"])
        self.worker.assert_awaited_once()
        resumed_specialist.assert_not_awaited()
        reviewer.assert_awaited_once()
        self.assertEqual(reviewer.await_args.kwargs["artifact_key"], f"milestone_{_MILESTONE}_review_r1")
        self.assertIn(deferred["deferral_id"], reviewer.await_args.kwargs["prompt"])
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [charged])
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [started])
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [deferred])
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])
        self.assertEqual(self.events(run_id, "milestone_passed"), [])
        self.assertEqual(self.milestone(run_id)["status"], TaskStatus.FAILED)
        first_rejection, rejection = self.events(run_id, "milestone_rejected")
        self.assertEqual(first_rejection["message"], _MINOR_FIX["summary"])
        self.assertIn("did not confirm every scope deferral", rejection["message"])
        self.assertEqual(fixture_git(self.repo, "rev-parse", branch), integrated_sha)


if __name__ == "__main__":
    unittest.main()
