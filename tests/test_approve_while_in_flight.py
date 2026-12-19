"""A task approved while another task still runs is scheduled by the same executor, not left behind."""
from __future__ import annotations

import asyncio
import json

from tests import repair_fixtures as fx
from tests.test_engine_poll_and_cleanup import EngineHarness
from unittest.mock import patch
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


class ApproveWhileInFlightTests(EngineHarness):
    async def test_a_halted_task_reopened_by_approval_runs_in_the_same_pass(self) -> None:
        plan_path = self.repo / "plan.json"
        plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Two", tasks=[
            TaskSpec("A", "Needs approval", reviewer_role=None), TaskSpec("B", "Slow", reviewer_role=None),
        ])])
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path)
        fx.legacy_sample(self.store, run_id)
        calls: list[str] = []
        b_started = asyncio.Event()
        approved = asyncio.Event()

        async def fake_execute(*, run_id: str, spec: TaskSpec, **_: object) -> bool:
            calls.append(spec.id)
            if spec.id == "A" and calls.count("A") == 1:
                # Stands in for a scope amendment: the task waits for a person and the run waits with it.
                self.store.update_task(run_id, "A", status=TaskStatus.WAITING_HUMAN)
                self.store.update_run_status(run_id, RunStatus.WAITING_HUMAN)
                return False
            if spec.id == "B":
                b_started.set()
                await approved.wait()
            self.store.update_task(run_id, spec.id, status=TaskStatus.PASSED)
            return True

        async def approve_while_b_runs() -> None:
            await b_started.wait()
            await asyncio.sleep(0.05)
            # What resolve_decision leaves behind when an executor still holds the run.
            self.store.update_task(run_id, "A", status=TaskStatus.PENDING)
            approved.set()

        self.enterContext(patch.object(self.engine, "_execute_task", side_effect=fake_execute))
        self.enterContext(patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True))
        self.write_config(poll_interval_sec=0.05)
        self.engine.config_loader.reload(force=True)
        approver = asyncio.create_task(approve_while_b_runs())
        status = await self.engine.execute_run(run_id)
        await approver

        self.assertEqual(calls.count("A"), 2, calls)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
