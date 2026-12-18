"""Acceptance examples for task reruns after the temporary worktree is cleaned (RFC 12)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_CASE,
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
from vibebaton.db import RunDecision, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import PlanDAG, RunStatus, TaskSpec, TaskStatus


_SIBLING_CASE = "tests/cases/rerun_sibling.json"
_PASS = {"verdict": "PASS", "summary": "The workbook case meets its contract."}
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "Changing the adapter requires separate approval."}
_FIRST_CASE = '{"worksheet_names": ["Summary"], "calculation_mode": "auto"}'
_SIBLING_FIRST = '{"worksheet_names": ["Data"], "calculation_mode": "auto"}'
_NEW_CASE = '{"worksheet_names": ["Summary", "Data"], "calculation_mode": "auto"}'
_SIBLING_NEW = '{"worksheet_names": ["Summary", "Data", "Chart"], "calculation_mode": "auto"}'
_VERIFY_CASE = """\
import json
import sys
from pathlib import Path

case_path = Path(sys.argv[1])
product = json.dumps(json.loads(case_path.read_text(encoding="utf-8")))
log_path = Path(__file__).with_name(case_path.stem + ".jsonl")
with log_path.open("a", encoding="utf-8") as log:
    print(product, file=log)
print(product)
"""


class TaskRerunAfterCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        self.config = self.repo / ".baton" / "baton.toml"
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
        # The verifier's per-case logs survive task worktree cleanup.
        self.verify_script = tmp / "verify_rerun_case.py"
        self.verify_script.write_text(_VERIFY_CASE, encoding="utf-8")

    def verify_cmd(self, case_path: str) -> str:
        return f'"{sys.executable}" "{self.verify_script}" {case_path}'

    def verified_products(self, task: TaskSpec) -> list[str]:
        case_path, = task.allowed_paths
        log_path = self.verify_script.with_name(Path(case_path).stem + ".jsonl")
        return log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []

    def start(self, plan: PlanDAG) -> str:
        plan_path = self.repo / ".baton" / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        policy = resolve_launch_policy("overnight", "step_by_step", ())
        # The scripted amendment uses the pre-contract rebuild after cleanup.
        run_id = self.engine.create_run(self.repo / ".baton" / "00_RFC.md", plan_path=plan_path, approval_policy=policy)
        return fx.legacy_sample(self.store, run_id)

    async def resume(self, run_id: str) -> None:
        # Both approval paths must verify the rebuild even in review-first mode.
        original = self.config.read_text(encoding="utf-8")
        self.config.write_text(original.replace(
            "[policies]\n", "[policies]\nmachine_gate_before_ai_review = false\n",
        ), encoding="utf-8")
        self.assertFalse(self.engine.config_loader.reload(force=True).policies.machine_gate_before_ai_review)
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.store.list_open_decisions(run_id), [])

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return events_of_kind(self.store, run_id, kind)

    def task_receipts(self, run_id: str, task_id: str) -> list[dict[str, Any]]:
        return [
            event for event in self.events(run_id, "gate_receipt")
            if event["payload"]["scope"] == "task" and event["task_id"] == task_id
        ]

    def assert_gate_receipt(self, task: TaskSpec, receipt: dict[str, Any], product: str) -> str:
        payload = receipt["payload"]
        self.assertEqual(payload["command"], task.verify_cmd)
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["output_tail"], product)
        sha = payload["candidate_sha"]
        self.assertTrue(sha)
        case_path, = task.allowed_paths
        self.assertEqual(fixture_git(self.repo, "show", f"{sha}:{case_path}"), product)
        return sha

    def assert_waiting_candidate(
        self, run_id: str, task: TaskSpec, decision: RunDecision, product: str,
    ) -> dict[str, Any]:
        self.assertEqual((decision["decision_kind"], decision["task_id"]), ("task_scope_amendment", task.id))
        stopped = self.store.get_task(run_id, task.id)
        self.assertEqual(stopped["status"], TaskStatus.WAITING_HUMAN)
        self.assertTrue(stopped["worktree_path"])
        self.assertFalse(Path(stopped["worktree_path"]).exists())
        self.assertTrue(stopped["branch_name"])
        self.assertEqual(fixture_git(self.repo, "branch", "--list", stopped["branch_name"]), "")

        self.assertEqual(self.verified_products(task), [product])
        receipt, = self.task_receipts(run_id, task.id)
        sha = self.assert_gate_receipt(task, receipt, product)
        self.assertEqual(decision["candidate_sha"], sha)
        self.assertTrue(self.engine.latest_gate_receipt_passed(run_id, task.id, sha))
        return receipt

    def assert_rebuilt_candidate(
        self,
        run_id: str,
        task: TaskSpec,
        old_receipt: dict[str, Any],
        product: str,
        approval_event_id: int,
    ) -> None:
        self.assertEqual(self.verified_products(task), [old_receipt["payload"]["output_tail"], product])
        original, fresh = self.task_receipts(run_id, task.id)
        self.assertEqual(original, old_receipt)
        self.assertLess(approval_event_id, fresh["id"])
        old_sha = old_receipt["payload"]["candidate_sha"]
        new_sha = self.assert_gate_receipt(task, fresh, product)
        self.assertNotEqual(new_sha, old_sha)
        self.assertTrue(self.engine.latest_gate_receipt_passed(run_id, task.id, new_sha))
        self.assertFalse(self.engine.latest_gate_receipt_passed(run_id, task.id, old_sha))
        self.assertEqual(self.store.get_task(run_id, task.id)["status"], TaskStatus.PASSED)

    async def test_human_approval_rebuilds_the_product_and_reruns_verify_cmd(self) -> None:
        plan = deskpilot_plan()
        task, = plan.milestones[0].tasks
        task.verify_cmd = self.verify_cmd(DESKPILOT_CASE)
        run_id = self.start(plan)
        worker = stub_executor({DESKPILOT_CASE: _FIRST_CASE}, {DESKPILOT_CASE: _NEW_CASE})
        reviewer = stub_reviewer(_AMENDMENT, _PASS)
        milestone_review = stub_reviewer(_PASS)

        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            return await {
                "bulk_worker": worker, "micro_orchestrator": reviewer, "milestone_reviewer": milestone_review,
            }[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        waiting, = self.store.list_open_decisions(run_id)
        old_receipt = self.assert_waiting_candidate(run_id, task, waiting, _FIRST_CASE)

        note = "Keep the workbook adapter outside this task."
        resolved = self.store.resolve_decision(
            run_id, "approve", note, decision_id=waiting["decision_id"],
            expected_policy_version=waiting["policy_version"], idempotency_key="approve-human-rerun",
        )
        self.assertTrue(resolved["should_start_daemon"])
        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            await self.resume(run_id)

        self.assertEqual(worker.await_count, 2)
        self.assertIn(note, worker.await_args.kwargs["prompt"])
        self.assertIn(note, reviewer.await_args.kwargs["prompt"])
        human, = self.events(run_id, "human_decision")
        self.assertEqual(
            (human["actor"], human["task_id"], human["payload"]["decision_id"]),
            ("human", task.id, waiting["decision_id"]),
        )
        self.assert_rebuilt_candidate(run_id, task, old_receipt, _NEW_CASE, human["id"])

    async def test_policy_auto_approval_rebuilds_the_sibling_without_a_human_decision(self) -> None:
        plan = deskpilot_plan()
        milestone, = plan.milestones
        task_a, = milestone.tasks
        task_a.verify_cmd = self.verify_cmd(DESKPILOT_CASE)
        task_b = TaskSpec(
            "M1-T06", "Add the sibling workbook case",
            allowed_paths=[_SIBLING_CASE], verify_cmd=self.verify_cmd(_SIBLING_CASE),
        )
        milestone.tasks.append(task_b)
        milestone.gate_commands.append(f'"{sys.executable}" scripts/verify_json.py {_SIBLING_CASE}')
        run_id = self.start(plan)
        workers = {
            task_a.id: stub_executor({DESKPILOT_CASE: _FIRST_CASE}, {DESKPILOT_CASE: _NEW_CASE}),
            task_b.id: stub_executor({_SIBLING_CASE: _SIBLING_FIRST}, {_SIBLING_CASE: _SIBLING_NEW}),
        }
        reviewers = {
            task_a.id: stub_reviewer(_AMENDMENT, _PASS),
            task_b.id: stub_reviewer(_AMENDMENT, _PASS),
        }
        milestone_review = stub_reviewer(_PASS)

        async def invoke(*, role_name: str, task_id: str | None = None, **kwargs: object) -> tuple[CLIResult, str]:
            if role_name == "bulk_worker":
                return await workers[task_id](**kwargs)
            if role_name == "micro_orchestrator":
                return await reviewers[task_id](**kwargs)
            self.assertEqual(role_name, "milestone_reviewer")
            return await milestone_review(**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        waiting = {decision["task_id"]: decision for decision in self.store.list_open_decisions(run_id)}
        self.assertEqual(set(waiting), {task_a.id, task_b.id})
        old_a = self.assert_waiting_candidate(run_id, task_a, waiting[task_a.id], _FIRST_CASE)
        old_b = self.assert_waiting_candidate(run_id, task_b, waiting[task_b.id], _SIBLING_FIRST)

        note = "Approve the first workbook case and auto-approve the sibling."
        resolved = self.store.resolve_decision(
            run_id, "approve", note, decision_id=waiting[task_a.id]["decision_id"],
            expected_policy_version=waiting[task_a.id]["policy_version"],
            idempotency_key="approve-policy-rerun", auto_approve_same_kind=True,
        )
        self.assertEqual(resolved, {
            "run_status": RunStatus.RUNNING, "remaining_open_decisions": 0, "should_start_daemon": True,
        })
        initial, ephemeral = self.events(run_id, "approval_policy_updated")
        self.assertEqual(ephemeral["payload"]["scope"], "run_ephemeral")
        self.assertEqual(ephemeral["payload"]["gates"], ["milestone_amendment", "milestone_signoff", "final_merge"])
        self.assertEqual(ephemeral["payload"]["version"], initial["payload"]["version"] + 1)
        automatic, = self.events(run_id, "auto_approved")
        self.assertEqual((automatic["actor"], automatic["task_id"]), ("engine", task_b.id))
        self.assertEqual(automatic["payload"]["decision_id"], waiting[task_b.id]["decision_id"])
        self.assertEqual(automatic["payload"]["source"], "policy")
        self.assertEqual(automatic["payload"]["policy_event_id"], ephemeral["id"])
        self.assertLess(ephemeral["id"], automatic["id"])

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            await self.resume(run_id)

        human, = self.events(run_id, "human_decision")
        self.assertEqual((human["actor"], human["task_id"]), ("human", task_a.id))
        self.assertEqual(human["payload"]["decision_id"], waiting[task_a.id]["decision_id"])
        self.assertLess(human["id"], ephemeral["id"])
        self.assertEqual(milestone_review.await_count, 1)
        for task_id in (task_a.id, task_b.id):
            self.assertEqual(workers[task_id].await_count, 2)
            self.assertEqual(reviewers[task_id].await_count, 2)
        self.assertIn(note, workers[task_a.id].await_args.kwargs["prompt"])
        self.assertIn("human project owner", reviewers[task_a.id].await_args.kwargs["prompt"].casefold())
        self.assertNotIn(note, workers[task_b.id].await_args.kwargs["prompt"])
        self.assertNotIn("human project owner", reviewers[task_b.id].await_args.kwargs["prompt"].casefold())

        self.assert_rebuilt_candidate(run_id, task_a, old_a, _NEW_CASE, human["id"])
        self.assert_rebuilt_candidate(run_id, task_b, old_b, _SIBLING_NEW, automatic["id"])


if __name__ == "__main__":
    unittest.main()
