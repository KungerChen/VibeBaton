"""Direct _merge_with_conflict_resolution conflict resolver tests."""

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


class TestConflictResolverMergeDirect(ConflictResolverCase):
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
