"""Scheduler poll interval and worktree-cleanup resilience, on a git-free engine harness."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateSuiteResult
from vibebaton.git_ops import GitError, WhitelistCheckResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, ReviewVerdict, RunStatus, TaskSpec, TaskStatus, VerdictKind


class EngineHarness(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config_path = self.repo / "baton.json"
        self.write_config(poll_interval_sec=1.0)
        self.rfc_path = self.repo / "rfc.md"
        self.rfc_path.write_text("# Engine harness", encoding="utf-8")
        self.store = StateStore(self.repo / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        self.git = self.enterContext(patch.multiple(
            "vibebaton.engine", ensure_git_ready=DEFAULT, ensure_branch=DEFAULT,
            create_worktree=DEFAULT, remove_worktree=DEFAULT,
            commit_worktree_changes=DEFAULT, merge_branch_into=DEFAULT, resolve_ref_sha=DEFAULT,
        ))
        self.git["ensure_git_ready"].return_value = "main"
        # A passing milestone records its branch commit; the harness has no real repository.
        self.git["resolve_ref_sha"].return_value = "0" * 40
        self.enterContext(patch(
            "vibebaton.engine.check_path_whitelist", return_value=WhitelistCheckResult(True, [], []),
        ))
        self.cli = self.enterContext(patch(
            "vibebaton.engine.run_provider_cli", return_value=CLIResult("ok", 0, "", "", 0, []),
        ))
        self.enterContext(patch("vibebaton.engine.run_gate_suite", return_value=GateSuiteResult(True, [])))

    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"auto_resolve_merge_conflicts": False},
            "providers": {"worker": {}},
            "roles": {"bulk_worker": {"provider": "worker", "model": "flash@low"}},
        }), encoding="utf-8")

    async def run_plan(self, task: TaskSpec) -> tuple[str, RunStatus]:
        plan_path = self.repo / "plan.json"
        plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Harness", tasks=[task])])
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path)
        return run_id, await self.engine.execute_run(run_id)


class SchedulerPollIntervalTests(EngineHarness):
    async def test_scheduler_wakes_at_the_configured_poll_interval(self) -> None:
        async def slow_worker(*args: object, **kwargs: object) -> CLIResult:
            await asyncio.sleep(0.6)
            return CLIResult("ok", 0, "", "", 0, [])

        self.cli.side_effect = slow_worker
        self.enterContext(patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True))
        real_get_tasks = self.store.get_tasks
        reads: list[str] = []

        def counting_get_tasks(run_id: str, *args: object, **kwargs: object) -> list:
            if kwargs.get("milestone_id") is not None:
                reads.append(run_id)
            return real_get_tasks(run_id, *args, **kwargs)

        self.enterContext(patch.object(self.store, "get_tasks", side_effect=counting_get_tasks))
        counts: dict[float, int] = {}
        for interval in (0.05, 30.0):
            with self.subTest(poll_interval_sec=interval):
                self.write_config(poll_interval_sec=interval)
                self.engine.config_loader.reload(force=True)
                reads.clear()

                _, status = await self.run_plan(TaskSpec("T1", "Slow task", reviewer_role=None))

                self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
                counts[interval] = len(reads)
        # A short interval re-reads the DAG while the task runs; a long one only wakes on completion.
        self.assertGreaterEqual(counts[0.05], 4, counts)
        self.assertLessEqual(counts[30.0], 3, counts)


class WorktreeCleanupFailureTests(EngineHarness):
    async def test_failed_cleanup_keeps_the_passed_task_and_milestone(self) -> None:
        self.git["remove_worktree"].side_effect = GitError(
            "git worktree remove failed: Permission denied\nerror: second line",
        )
        self.enterContext(patch("vibebaton.engine.get_diff_against", return_value=""))
        self.enterContext(patch.object(
            self.engine, "_run_review", return_value=ReviewVerdict("M1", "reviewer", VerdictKind.PASS, "OK"),
        ))

        run_id, status = await self.run_plan(TaskSpec("T1", "Passing task", reviewer_role=None))

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PASSED.value)
        (milestone,) = self.store.get_milestones(run_id)
        self.assertEqual(milestone["status"], TaskStatus.PASSED.value)
        warnings = [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "worktree_cleanup_warning"]
        self.assertEqual([(e["task_id"], e["milestone_id"]) for e in warnings], [("T1", None), (None, "M1")])
        for event in warnings:
            self.assertEqual(event["actor"], "engine")
            self.assertTrue(event["message"].startswith("Could not remove worktree "), event["message"])
            self.assertTrue(event["message"].endswith(": git worktree remove failed: Permission denied"))
        self.assertNotIn("run_exception", [e["kind"] for e in self.store.get_events(run_id, limit=-1)])


class TaskBranchSwitchTests(EngineHarness):
    async def test_a_worker_that_left_its_task_branch_is_not_merged_as_passed(self) -> None:
        # The worker ran `git checkout -b fix`: the worktree HEAD no longer matches the task branch.
        self.git["resolve_ref_sha"].side_effect = lambda workdir, ref: "1" * 40 if ref == "HEAD" else "0" * 40
        self.enterContext(patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True))

        run_id, _ = await self.run_plan(TaskSpec("T1", "Switches branch", reviewer_role=None))

        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.FAILED.value)
        self.git["merge_branch_into"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
