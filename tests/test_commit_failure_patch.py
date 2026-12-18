"""Golden Example tests for M2 task commit failure patch preservation and event ordering."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import repair_fixtures as fx
from tests.no_identity_env import init_repo_without_identity, no_identity_env, run_git
from vibebaton import engine as engine_module
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.git_ops import GitError, resolve_ref_sha
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


def _events_for_task(store: StateStore, run_id: str, task_id: str, kind: str | None = None) -> list[dict[str, Any]]:
    return [
        event
        for event in store.get_events(run_id, task_id=task_id, limit=-1)
        if kind is None or event["kind"] == kind
    ]


class CommitFailurePatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config_path = self.root / "baton.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "daemon": {"prevent_sleep_windows": False},
                    "notifications": {"enabled": False},
                    "pricing": {"auto_sync": False},
                    "diagnosis": {"auto_apply": False},
                    "policies": {"auto_resolve_merge_conflicts": False},
                    "providers": {"worker": {"command": ["worker", "--model", "{model}"], "max_concurrency": 4}},
                    "roles": {
                        "bulk_worker": {"provider": "worker", "model": "flash@low"},
                        "critical_executor": {"provider": "worker", "model": "flash@low"},
                        "milestone_reviewer": {"provider": "worker", "model": "flash@low"},
                    },
                }
            ),
            encoding="utf-8",
        )
        self.rfc_path = self.root / "rfc.md"
        self.rfc_path.write_text("# Commit failure patch test\n\n## Verification & Acceptance Criteria\n1. Commit the requested files.\n", encoding="utf-8")
        self.enterContext(mock.patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        self.enterContext(
            mock.patch(
                "vibebaton.engine.diagnosis.auto_diagnose_failed_run",
                new=mock.AsyncMock(return_value=None),
            )
        )

    def _write_plan(self, tasks: list[TaskSpec]) -> Path:
        plan_path = self.root / "plan.json"
        plan = PlanDAG(
            "v1",
            "Commit Failure Patch",
            [MilestoneSpec("M1", "Patch milestone", tasks=tasks)],
        )
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        return plan_path

    def _make_engine(self, repo: Path) -> tuple[StateStore, OrchestrationEngine]:
        store = StateStore(repo / ".baton" / "state.sqlite")
        engine = OrchestrationEngine(repo, HotReloadConfig(self.config_path), store)
        return store, engine

    def _install_failing_commit_msg_hook(self, repo: Path) -> Path:
        hooks_dir = repo / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        hook_path = hooks_dir / "commit-msg"
        hook_path.write_text(
            "#!/bin/sh\necho \"commit-msg hook rejected commit\" >&2\nexit 1\n",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(hook_path, 0o755)
        return hook_path

    async def test_commit_failure_saves_patch_relative_to_merge_base_and_logs_events(self) -> None:
        await self._check_sibling_commit_failure(legacy=True)

    async def test_v1_failed_commit_keeps_uncommitted_sibling_edits(self) -> None:
        await self._check_sibling_commit_failure(legacy=False)

    async def _check_sibling_commit_failure(self, *, legacy: bool) -> None:
        repo = init_repo_without_identity(
            self.root / "repo-sibling-merge",
            files={"README.md": "line 1\nline 2\n"},
        )
        plan_path = self._write_plan(
            [
                TaskSpec(
                    "T1",
                    "Sibling task that merges first",
                    reviewer_role=None,
                    max_self_heal=0,
                    pinned=True,
                    assigned_model="flash@low",
                ),
                TaskSpec(
                    "T2-Fail",
                    "Failing task with mixed-case id",
                    reviewer_role=None,
                    max_self_heal=0,
                    pinned=True,
                    assigned_model="flash@low",
                ),
            ]
        )
        store, engine = self._make_engine(repo)

        failing_checked_out = asyncio.Event()
        sibling_merged = asyncio.Event()
        orig_complete_task = store.complete_task

        def complete_and_notify(rid: str, milestone_id: str, task_id: str, **kwargs: Any) -> None:
            orig_complete_task(rid, milestone_id, task_id, **kwargs)
            if task_id == "T1":
                sibling_merged.set()

        async def fake_provider_cli(provider: Any, **kwargs: Any) -> CLIResult:
            workdir = Path(kwargs["workdir"])
            task_id = kwargs["extra_env"]["VIBEBATON_TASK_ID"]
            if task_id == "T1":
                await asyncio.wait_for(failing_checked_out.wait(), timeout=20)
                (workdir / "sibling.txt").write_text("merged by sibling\n", encoding="utf-8", newline="\n")
                return CLIResult("ok", 0, "sibling done", "", 0.0, [])

            self.assertEqual(task_id, "T2-Fail")
            failing_checked_out.set()
            await asyncio.wait_for(sibling_merged.wait(), timeout=20)
            self._install_failing_commit_msg_hook(repo)
            (workdir / "README.md").write_text("line 1\nmodified by T2\n", encoding="utf-8", newline="\n")
            new_file = workdir / "src" / "new_feature.py"
            new_file.parent.mkdir(parents=True, exist_ok=True)
            new_file.write_text("def added() -> str:\n    return 'ok'\n", encoding="utf-8", newline="\n")
            return CLIResult("ok", 0, "t2 edits ready", "", 0.0, [])

        with (
            no_identity_env(),
            mock.patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider_cli),
            mock.patch.object(store, "complete_task", side_effect=complete_and_notify),
        ):
            initial_sha = resolve_ref_sha(repo, "HEAD")
            run_id = engine.create_run(self.rfc_path, plan_path=plan_path)
            if legacy:
                fx.legacy_sample(store, run_id)
            status = await engine.execute_run(run_id)

            self.assertEqual(status, RunStatus.FAILED)

            milestone_row = next(m for m in store.get_milestones(run_id) if m["id"] == "M1")
            milestone_tip = resolve_ref_sha(repo, milestone_row["branch_name"])
            self.assertNotEqual(milestone_tip, initial_sha)

            sibling_task = store.get_task(run_id, "T1")
            failing_task = store.get_task(run_id, "T2-Fail")
            assert sibling_task is not None and failing_task is not None
            self.assertEqual(sibling_task["status"], TaskStatus.PASSED.value)
            self.assertEqual(failing_task["status"], TaskStatus.FAILED.value)
            self.assertEqual(failing_task["attempts"], 1)

            worktree_path = Path(failing_task["worktree_path"])
            if legacy:
                self.assertFalse(worktree_path.exists())
            else:
                self.assertTrue(worktree_path.is_dir())
                self.assertEqual((worktree_path / "README.md").read_text(encoding="utf-8"), "line 1\nmodified by T2\n")
                self.assertEqual((worktree_path / "src" / "new_feature.py").read_text(encoding="utf-8"),
                                 "def added() -> str:\n    return 'ok'\n")

            expected_patch_rel = f".baton/runs/{run_id}/patches/T2-Fail-attempt1.patch"
            patch_path = repo / expected_patch_rel
            self.assertTrue(patch_path.is_file())
            patch_text = patch_path.read_text(encoding="utf-8")
            self.assertIn("src/new_feature.py", patch_text)
            self.assertIn("def added() -> str:", patch_text)

            last_error = str(failing_task["last_error"] or "")
            self.assertIn("Changes saved as patch:", last_error)
            self.assertTrue(last_error.endswith(f"\nChanges saved as patch: {expected_patch_rel}"))

            task_events = _events_for_task(store, run_id, "T2-Fail")
            git_errors = [e for e in task_events if e["kind"] == "git_error"]
            commit_failed = [e for e in task_events if e["kind"] == "task_commit_failed"]
            self.assertEqual(len(git_errors), 1)
            self.assertEqual(len(commit_failed), 1)
            self.assertLess(int(git_errors[0]["id"]), int(commit_failed[0]["id"]))

            self.assertEqual(commit_failed[0]["message"], f"Commit failed; changes saved as patch {expected_patch_rel}")
            payload = json.loads(commit_failed[0]["payload_json"])
            self.assertEqual(set(payload.keys()), {"patch", "base_sha", "files", "error"})
            self.assertEqual(payload["patch"], expected_patch_rel)
            self.assertEqual(payload["base_sha"], initial_sha)
            self.assertEqual(sorted(payload["files"]), ["README.md", "src/new_feature.py"])
            self.assertIn("commit-msg hook rejected commit", payload["error"])
            self.assertLessEqual(len(payload["error"]), 1000)

            verify_wt = self.root / "verify-detached-base"
            run_git(repo, "worktree", "add", "--detach", str(verify_wt), payload["base_sha"])
            try:
                check_proc = run_git(verify_wt, "apply", "--check", "--binary", str(patch_path), check=False)
                self.assertEqual(check_proc.returncode, 0, check_proc.stderr)
                run_git(verify_wt, "apply", "--binary", str(patch_path))
                self.assertEqual((verify_wt / "src" / "new_feature.py").read_text(encoding="utf-8"), "def added() -> str:\n    return 'ok'\n")
                self.assertEqual((verify_wt / "README.md").read_text(encoding="utf-8"), "line 1\nmodified by T2\n")
            finally:
                run_git(repo, "worktree", "remove", "--force", str(verify_wt), check=False)

    async def test_patch_write_failure_logs_null_patch_and_truncates_payload(self) -> None:
        await self._check_failed_patch_write(legacy=True)

    async def test_v1_failed_patch_write_keeps_staged_draft(self) -> None:
        await self._check_failed_patch_write(legacy=False)

    async def _check_failed_patch_write(self, *, legacy: bool) -> None:
        repo = init_repo_without_identity(self.root / "repo-write-failure")
        plan_path = self._write_plan(
            [
                TaskSpec(
                    "T1",
                    "Write file then fail patch save",
                    reviewer_role=None,
                    max_self_heal=0,
                    pinned=True,
                    assigned_model="flash@low",
                )
            ]
        )
        store, engine = self._make_engine(repo)
        long_git_error = "commit hook failed: " + ("E" * 1200)
        long_save_reason = "disk write error: " + ("R" * 400)

        async def fake_provider_cli(provider: Any, **kwargs: Any) -> CLIResult:
            workdir = Path(kwargs["workdir"])
            (workdir / "feature.txt").write_text("hello\n", encoding="utf-8", newline="\n")
            return CLIResult("ok", 0, "done", "", 0.0, [])

        def fail_commit(worktree_dir: Path, message: str, **kwargs: Any) -> bool:
            run_git(worktree_dir, "add", "-A", "feature.txt")
            raise GitError(long_git_error)

        with (
            no_identity_env(),
            mock.patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider_cli),
            mock.patch("vibebaton.engine.commit_worktree_changes", side_effect=fail_commit),
            mock.patch.object(Path, "write_bytes", side_effect=OSError(long_save_reason)),
        ):
            run_id = engine.create_run(self.rfc_path, plan_path=plan_path)
            if legacy:
                fx.legacy_sample(store, run_id)
            status = await engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.FAILED)
        task = store.get_task(run_id, "T1")
        assert task is not None
        self.assertEqual(task["status"], TaskStatus.FAILED.value)
        if legacy:
            self.assertFalse(Path(task["worktree_path"]).exists())
        else:
            draft = Path(task["worktree_path"]) / "feature.txt"
            self.assertEqual(draft.read_text(encoding="utf-8"), "hello\n")
        self.assertNotIn("Changes saved as patch:", str(task["last_error"] or ""))

        events = _events_for_task(store, run_id, "T1")
        git_errors = [e for e in events if e["kind"] == "git_error"]
        commit_failed = [e for e in events if e["kind"] == "task_commit_failed"]
        self.assertEqual(len(git_errors), 1)
        self.assertEqual(len(commit_failed), 1)
        self.assertLess(int(git_errors[0]["id"]), int(commit_failed[0]["id"]))
        self.assertEqual(commit_failed[0]["message"], "Commit failed; changes could not be saved")

        payload = json.loads(commit_failed[0]["payload_json"])
        self.assertIsNone(payload["patch"])
        self.assertEqual(len(payload["error"]), 1000)
        self.assertEqual(len(payload["reason"]), 300)
        self.assertTrue(payload["reason"].startswith("disk write error: "))

    async def test_empty_diff_before_add_logs_warning_only(self) -> None:
        await self._check_before_add(legacy=True)

    async def test_v1_before_add_keeps_untracked_draft(self) -> None:
        await self._check_before_add(legacy=False)

    async def _check_before_add(self, *, legacy: bool) -> None:
        repo = init_repo_without_identity(self.root / "repo-empty-diff")
        plan_path = self._write_plan(
            [
                TaskSpec(
                    "T1",
                    "Fail before git add",
                    reviewer_role=None,
                    max_self_heal=0,
                    pinned=True,
                    assigned_model="flash@low",
                )
            ]
        )
        store, engine = self._make_engine(repo)

        async def fake_provider_cli(provider: Any, **kwargs: Any) -> CLIResult:
            workdir = Path(kwargs["workdir"])
            (workdir / "untracked.txt").write_text("not staged\n", encoding="utf-8", newline="\n")
            return CLIResult("ok", 0, "done", "", 0.0, [])

        with (
            no_identity_env(),
            mock.patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider_cli),
            mock.patch("vibebaton.engine.commit_worktree_changes", side_effect=GitError("git add failed before staging")),
            self.assertLogs("vibebaton.engine", level="WARNING") as captured_logs,
        ):
            run_id = engine.create_run(self.rfc_path, plan_path=plan_path)
            if legacy:
                fx.legacy_sample(store, run_id)
            status = await engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.FAILED)
        self.assertTrue(any("empty staged diff" in line for line in captured_logs.output))
        task = store.get_task(run_id, "T1")
        assert task is not None
        self.assertEqual(task["status"], TaskStatus.FAILED.value)
        if legacy:
            self.assertFalse(Path(task["worktree_path"]).exists())
        else:
            draft = Path(task["worktree_path"]) / "untracked.txt"
            self.assertEqual(draft.read_text(encoding="utf-8"), "not staged\n")
        self.assertNotIn("Changes saved as patch:", str(task["last_error"] or ""))

        self.assertEqual(len(_events_for_task(store, run_id, "T1", "git_error")), 1)
        self.assertEqual(_events_for_task(store, run_id, "T1", "task_commit_failed"), [])
        self.assertFalse((repo / ".baton" / "runs" / run_id / "patches").exists())

    async def test_other_git_errors_and_retry_attempt_numbering(self) -> None:
        repo = init_repo_without_identity(self.root / "repo-other-and-retry")
        plan_path = self._write_plan(
            [
                TaskSpec(
                    "T1",
                    "Retry increments attempt suffix",
                    reviewer_role=None,
                    max_self_heal=0,
                    pinned=True,
                    assigned_model="flash@low",
                )
            ]
        )
        store, engine = self._make_engine(repo)

        async def fake_provider_cli(provider: Any, **kwargs: Any) -> CLIResult:
            workdir = Path(kwargs["workdir"])
            (workdir / "retry.txt").write_text("content\n", encoding="utf-8", newline="\n")
            return CLIResult("ok", 0, "done", "", 0.0, [])

        with (
            no_identity_env(),
            mock.patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider_cli),
        ):
            self._install_failing_commit_msg_hook(repo)
            run_id = engine.create_run(self.rfc_path, plan_path=plan_path)
            self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)
            self.assertTrue((repo / ".baton" / "runs" / run_id / "patches" / "T1-attempt1.patch").is_file())

            store.retry_failed_run(run_id)
            self.assertEqual(await engine.resume_run(run_id), RunStatus.FAILED)
            self.assertTrue((repo / ".baton" / "runs" / run_id / "patches" / "T1-attempt2.patch").is_file())
            task = store.get_task(run_id, "T1")
            assert task is not None
            self.assertEqual(task["attempts"], 2)
            self.assertTrue(str(task["last_error"]).endswith(f"\nChanges saved as patch: .baton/runs/{run_id}/patches/T1-attempt2.patch"))

        # Non-commit GitError (e.g. whitelist check) must not emit task_commit_failed or write a patch.
        repo2 = init_repo_without_identity(self.root / "repo-non-commit-git-error")
        store2, engine2 = self._make_engine(repo2)
        with (
            no_identity_env(),
            mock.patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider_cli),
            mock.patch("vibebaton.engine.check_path_whitelist", side_effect=GitError("whitelist git error")),
        ):
            run_id2 = engine2.create_run(self.rfc_path, plan_path=plan_path)
            self.assertEqual(await engine2.execute_run(run_id2), RunStatus.FAILED)

        self.assertEqual(len(_events_for_task(store2, run_id2, "T1", "git_error")), 1)
        self.assertEqual(_events_for_task(store2, run_id2, "T1", "task_commit_failed"), [])
        self.assertFalse((repo2 / ".baton" / "runs" / run_id2 / "patches").exists())


if __name__ == "__main__":
    unittest.main()
