"""Conflict resolver failure-path and direct _merge_with_conflict_resolution tests."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests._conflict_resolver_support import ConflictResolverCase
from vibebaton.approval_policy import APPROVAL_PRESETS
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.engine import OrchestrationEngine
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

    def _prepare_conflict_branches(self) -> tuple[OrchestrationEngine, str, str, str]:
        source_branch = f"baton/{self.run_id[-6:]}/t-alerts"
        target_branch = self.milestone_branch
        self.git("checkout", "-b", target_branch, "main")
        (self.repo / "features.txt").write_text(self.task_edits["T-EXPORT"], encoding="utf-8")
        self.git("add", "features.txt")
        self.git("commit", "-m", "Add export")
        target_before = self.git("rev-parse", f"refs/heads/{target_branch}").strip()

        self.git("checkout", "-b", source_branch, "main")
        (self.repo / "features.txt").write_text(self.task_edits["T-ALERTS"], encoding="utf-8")
        self.git("add", "features.txt")
        self.git("commit", "-m", "Add alerts")
        self.git("checkout", "main")

        cfg_path = self.root / "baton-cancel.json"
        cfg_path.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False,
                       "worktree_root": str(self.worktrees)},
            "policies": {
                "auto_resolve_merge_conflicts": True,
                "max_conflict_resolve_attempts": 2,
                "require_human_approval_at": APPROVAL_PRESETS["smart_guard"],
            },
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"test": {"max_concurrency": 2, "command": ["test-cli", "--model", "{model}"]}},
            "roles": {
                role: {"provider": "test", "model": role}
                for role in ("tactical_planner", "critical_executor", "conflict_resolver", "milestone_reviewer")
            },
        }), encoding="utf-8")
        engine = OrchestrationEngine(self.repo, HotReloadConfig(cfg_path), self.store)
        return engine, source_branch, target_branch, target_before

    def test_cancel_during_conflict_resolver_cancels_inner_coro_and_aborts_merge(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()

        async def scenario() -> None:
            entered = asyncio.Event()
            release = asyncio.Event()
            inner_cancelled = asyncio.Event()
            merged_calls = 0

            def on_merged() -> None:
                nonlocal merged_calls
                merged_calls += 1

            async def hanging_invoke_role(*args: Any, **kwargs: Any) -> tuple[CLIResult, str]:
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    inner_cancelled.set()
                    raise
                return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

            with patch.object(engine, "_invoke_role", side_effect=hanging_invoke_role):
                task = asyncio.create_task(engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=None,
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                ))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=10.0)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, timeout=3.0)
                finally:
                    release.set()
                    if not task.done():
                        await asyncio.gather(task, return_exceptions=True)

            self.assertTrue(inner_cancelled.is_set(), "Inner resolver coroutine did not receive CancelledError")
            self.assertEqual(merged_calls, 0)

        asyncio.run(scenario())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])

    def test_cancel_during_merge_gate_checker_cancels_inner_coro_and_aborts_merge(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()

        async def scenario() -> None:
            gate_entered = asyncio.Event()
            release = asyncio.Event()
            gate_cancelled = asyncio.Event()
            merged_calls = 0

            def on_merged() -> None:
                nonlocal merged_calls
                merged_calls += 1

            async def resolve_ok(*args: Any, workdir: Path, **kwargs: Any) -> tuple[CLIResult, str]:
                (workdir / "features.txt").write_text(self.merged, encoding="utf-8")
                return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

            async def hanging_run_gates(*args: Any, **kwargs: Any) -> Any:
                gate_entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    gate_cancelled.set()
                    raise
                raise AssertionError("Gate should have been cancelled")

            with (
                patch.object(engine, "_invoke_role", side_effect=resolve_ok),
                patch.object(engine, "_run_gates", side_effect=hanging_run_gates),
            ):
                task = asyncio.create_task(engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=[f'"{sys.executable}" verify.py'],
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                ))
                try:
                    await asyncio.wait_for(gate_entered.wait(), timeout=10.0)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, timeout=3.0)
                finally:
                    release.set()
                    if not task.done():
                        await asyncio.gather(task, return_exceptions=True)

            self.assertTrue(gate_cancelled.is_set(), "Inner gate coroutine did not receive CancelledError")
            self.assertEqual(merged_calls, 0)

        asyncio.run(scenario())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])

    def test_direct_merge_with_conflict_resolution_succeeds_and_calls_on_merged(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()
        merged_calls = 0

        def on_merged() -> None:
            nonlocal merged_calls
            merged_calls += 1

        async def resolve_ok(*args: Any, workdir: Path, **kwargs: Any) -> tuple[CLIResult, str]:
            (workdir / "features.txt").write_text(self.merged, encoding="utf-8")
            return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

        async def scenario() -> dict[str, Any]:
            with patch.object(engine, "_invoke_role", side_effect=resolve_ok):
                return await engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=[f'"{sys.executable}" verify.py'],
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                )

        result = asyncio.run(scenario())
        self.assertTrue(result["merged"])
        self.assertTrue(result["resolved_by_ai"])
        self.assertEqual(result["conflicts"], ["features.txt"])
        self.assertEqual(merged_calls, 1)
        self.assertNotEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(self.git("show", f"{target_branch}:features.txt"), self.merged)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])
